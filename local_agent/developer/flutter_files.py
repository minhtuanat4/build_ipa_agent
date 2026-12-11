"""Workspace-contained, backed-up Flutter configuration and artifact operations."""
import hashlib
import json
import os
import plistlib
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

from pydantic import Field, field_validator
from ..models import Model
from ..errors import AgentError


class FlutterParameters(Model):
    project_path: str
    main_file: str = Field(pattern=r'^main_(?:alpha|beta|prod)\.dart$')
    bundle_display_name: str = Field(min_length=1, max_length=100)
    product_bundle_identifier: str = Field(pattern=r'^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$')
    provisioning_profile_specifier: str = Field(min_length=1, max_length=200)
    offline_pub: bool = False
    allow_developer_network: bool = False
    build_timeout: int = Field(default=3600, ge=1, le=7200)
    dependency_timeout: int = Field(default=900, ge=1, le=3600)
    polling_interval: float = Field(default=1, ge=.2, le=10)
    pod_lock_delay: float = Field(default=1.5, ge=0, le=60)
    restore_on_success: bool = False
    restore_on_failure: bool = False

    @field_validator('bundle_display_name', 'provisioning_profile_specifier')
    @classmethod
    def safe_text(cls, value):
        if any(ord(c) < 32 for c in value) or any(x in value for x in ('//', '/*', '*/', '$(', '${', '\\')):
            raise ValueError('Value contains unsupported build-setting syntax')
        return value


class FileController:
    required = ('pubspec.yaml', 'ios/Podfile', 'ios/Flutter/Release.xcconfig', 'ios/Runner.xcodeproj/project.pbxproj')

    def __init__(self, parameters, storage):
        self.parameters = parameters
        self.root = Path(parameters.project_path).expanduser().resolve(strict=True)
        self.storage = Path(storage)
        self.backups = {}

    def path(self, relative):
        path = self.root / relative
        if path.is_symlink() or not path.resolve().is_relative_to(self.root):
            raise AgentError('Workspace path escapes authorized project')
        return path

    def validate(self):
        import yaml
        for relative in self.required:
            if not self.path(relative).is_file():
                raise AgentError('Required Flutter project file is missing: ' + relative)
        pubspec = yaml.safe_load(self.path('pubspec.yaml').read_text())
        if not isinstance(pubspec, dict) or 'flutter' not in pubspec.get('dependencies', {}):
            raise AgentError('pubspec.yaml does not declare a Flutter dependency')
        return self.plan()

    @staticmethod
    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None

    @staticmethod
    def atomic(path, data):
        fd, temporary = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
            if path.exists():
                os.chmod(temporary, path.stat().st_mode & 0o777)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def backup(self, relative):
        if relative in self.backups:
            return
        path = self.path(relative)
        self.storage.mkdir(parents=True, exist_ok=True, mode=0o700)
        original = path.read_bytes() if path.exists() else None
        backup = self.storage / (str(len(self.backups)) + '.backup')
        if original is not None:
            with backup.open('xb') as stream:
                stream.write(original)
            backup.chmod(0o600)
        self.backups[relative] = {'backup':str(backup), 'existed':original is not None, 'expected':self.digest(path)}

    @staticmethod
    def project_data(path):
        result = subprocess.run(['/usr/bin/plutil', '-convert', 'json', '-o', '-', str(path)], capture_output=True, timeout=15)
        if result.returncode:
            raise AgentError('Xcode project is not a valid property list')
        return json.loads(result.stdout)

    def edits(self):
        xc = self.path('ios/Flutter/Release.xcconfig')
        raw = xc.read_bytes()
        text = raw.decode('utf-8-sig')
        pattern = re.compile(r'^(\s*BUNDLE_DISPLAY_NAME\s*=\s*)([^\r\n]*)(\r?)$', re.M)
        matches = list(pattern.finditer(text))
        if len(matches) != 1:
            raise AgentError('Expected one BUNDLE_DISPLAY_NAME entry')
        match = matches[0]
        old = match[2]
        comment = ''
        if '//' in old:
            old, comment = old.split('//', 1)
            comment = ' //' + comment
        replacement = match[1] + self.parameters.bundle_display_name + comment + match[3]
        updated = text[:match.start()] + replacement + text[match.end():]
        encoding = 'utf-8-sig' if raw.startswith(b'\xef\xbb\xbf') else 'utf-8'
        pbx = self.path('ios/Runner.xcodeproj/project.pbxproj')
        data = self.project_data(pbx)
        objects = data['objects']
        targets = [obj for obj in objects.values() if obj.get('isa') == 'PBXNativeTarget' and obj.get('name') == 'Runner' and obj.get('productType') == 'com.apple.product-type.application']
        if len(targets) != 1:
            raise AgentError('Runner application target is missing or ambiguous')
        ids = objects[targets[0]['buildConfigurationList']]['buildConfigurations']
        release = [key for key in ids if objects[key].get('name') == 'Release']
        if len(release) != 1:
            raise AgentError('Runner Release configuration is missing or ambiguous')
        settings = objects[release[0]]['buildSettings']
        desired = {'PRODUCT_BUNDLE_IDENTIFIER[sdk=iphoneos*]':self.parameters.product_bundle_identifier,
                   'PROVISIONING_PROFILE_SPECIFIER[sdk=iphoneos*]':self.parameters.provisioning_profile_specifier}
        if not all(key in settings for key in desired):
            raise AgentError('Required conditional Release signing keys are missing')
        original = pbx.read_bytes()
        source = original.decode('utf-8')
        # The configuration can contain baseConfigurationReference and other
        # attributes before buildSettings. Bound the search to this exact object.
        block = re.search(r'(?m)^\s*' + re.escape(release[0]) + r'\s*(?:/\*[^\n]*\*/)?\s*=\s*\{\s*isa = XCBuildConfiguration;[^{}]*?buildSettings = \{(?P<settings>.*?)\n\s*\};', source, re.S)
        if not block:
            raise AgentError('Cannot safely locate Release settings in project source')
        segment = block['settings']
        for key, value in desired.items():
            entry = re.compile(r'("' + re.escape(key) + r'"\s*=\s*)(?:"(?:\\.|[^"\\])*"|[^;\n]+);')
            if len(entry.findall(segment)) != 1:
                raise AgentError('Ambiguous signing entry in Release configuration')
            segment = entry.sub(lambda m: m[1] + json.dumps(value, ensure_ascii=False) + ';', segment)
        modified = source[:block.start('settings')] + segment + source[block.end('settings'):]
        expected_data = json.loads(json.dumps(data))
        expected_data['objects'][release[0]]['buildSettings'].update(desired)
        return {'ios/Flutter/Release.xcconfig':updated.encode(encoding), 'ios/Runner.xcodeproj/project.pbxproj':modified.encode('utf-8')}, {'display_name':old.strip(), 'signing':{key:settings[key] for key in desired}}, expected_data

    def plan(self):
        _, current, _ = self.edits()
        return {'project_path':str(self.root), 'current':current, 'proposed':self.parameters.model_dump(),
                'files_to_modify':list(self.required[2:]), 'files_to_delete':['ios/Podfile.lock'], 'output':str(self.root/'build/ios/ipa')}

    def update(self):
        original_hashes = {name:self.digest(self.path(name)) for name in self.required[2:]}
        changes, _, expected = self.edits()
        # Validate edited project before touching either source file.
        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory)/'project.pbxproj'
            candidate.write_bytes(changes['ios/Runner.xcodeproj/project.pbxproj'])
            if self.project_data(candidate) != expected:
                raise AgentError('Project edit changed unexpected settings')
        for relative, data in changes.items():
            if self.digest(self.path(relative)) != original_hashes[relative]:
                raise AgentError("Configuration changed during planning; edit refused")
            self.backup(relative)
            if self.digest(self.path(relative)) != self.backups[relative]['expected']:
                raise AgentError('File changed after backup')
            self.atomic(self.path(relative), data)
            self.backups[relative]['expected'] = self.digest(self.path(relative))
            if self.path(relative).read_bytes() != data:
                raise AgentError('Configuration write verification failed')
        return {'verified':True}

    def restore(self):
        conflicts = [name for name, record in self.backups.items() if self.digest(self.path(name)) != record['expected']]
        if conflicts:
            raise AgentError('Restoration conflict; backups preserved for manual review')
        for name, record in self.backups.items():
            if record['existed']:
                self.atomic(self.path(name), Path(record['backup']).read_bytes())
            elif self.path(name).exists():
                self.path(name).unlink()

    def verify_ipa(self, started):
        results = []
        for path in self.path('build/ios/ipa').glob('*.ipa'):
            if path.is_symlink() or not path.is_file() or path.stat().st_size == 0 or path.stat().st_mtime < started:
                continue
            with zipfile.ZipFile(path) as archive:
                infos = [name for name in archive.namelist() if re.fullmatch(r'Payload/[^/]+\.app/Info.plist', name)]
                if len(infos) != 1 or archive.getinfo(infos[0]).file_size > 2_000_000 or archive.testzip():
                    raise AgentError('Invalid IPA application archive')
                info = plistlib.loads(archive.read(infos[0]))
            display = info.get('CFBundleDisplayName', info.get('CFBundleName'))
            if info.get('CFBundleIdentifier') != self.parameters.product_bundle_identifier or display != self.parameters.bundle_display_name:
                raise AgentError('IPA application identity does not match requested configuration')
            results.append({'path':str(path), 'size':path.stat().st_size, 'modified':path.stat().st_mtime,
                            'sha256':self.digest(path), 'bundle_identifier':info['CFBundleIdentifier'], 'display_name':display})
        if not results:
            raise AgentError('No newly generated valid IPA found')
        return {'verified':True, 'artifacts':results}
