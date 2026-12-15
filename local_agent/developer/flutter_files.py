"""Workspace-contained, backed-up Flutter configuration and artifact operations."""
from datetime import datetime, timezone
import hashlib
import json
import os
import plistlib
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

from pydantic import Field, SecretStr, StrictBool, field_validator, model_validator
from ..models import Model
from ..errors import AgentError


class BuildSettings(Model):
    status: StrictBool = True
    git_fetch: StrictBool = True
    git_pull: StrictBool = True
    update_configuration: StrictBool = True
    update_main_configuration: StrictBool = True
    flutter_clean: StrictBool = True
    flutter_pub_get: StrictBool = True
    remove_pod_lock: StrictBool = True
    pod_install: StrictBool = True


class DistributionSettings(BuildSettings):
    @model_validator(mode='before')
    @classmethod
    def migrate_enabled(cls, value):
        if not isinstance(value, dict):
            return value
        value = dict(value)
        if 'enabled' in value:
            legacy = value.pop('enabled')
            if type(legacy) is not bool or ('status' in value and value['status'] is not legacy):
                raise ValueError('Conflicting or invalid distribution enabled/status')
            value['status'] = legacy
        if value.get('status') is False:
            return {'status': False}
        return value

    distribution_poll_interval: float = Field(default=80, gt=0)
    distribution_timeout: float = Field(default=1800, gt=0, le=86400)
    ui_poll_interval: float = Field(default=2, gt=0)
    ui_timeout: float = Field(default=120, gt=0, le=86400)


class UploadSettings(Model):
    status: StrictBool = True
    saved_ipa: StrictBool = True
    upload_web: StrictBool = True
    website_url: str | None = None
    username_env: str | None = None
    password_env: str | None = None
    username: SecretStr | None = Field(default=None, exclude=True)
    password: SecretStr | None = Field(default=None, exclude=True)
    existing_ipa: str | None = None
    export_directory: str | None = None
    allow_insecure_http_auth: StrictBool = False
    launcher_shortcut: list[str] = Field(default_factory=lambda: ['option', 'space'])
    new_window_shortcut: list[str] = Field(default_factory=lambda: ['command', 'n'])
    ui_delay: float = Field(default=1, ge=0, le=60)
    navigation_retry_limit: int = Field(default=1, ge=0, le=1)
    ui_timeout: float = Field(default=120, gt=0, le=3600)

    @model_validator(mode='before')
    @classmethod
    def legacy_inline_credentials(cls, value):
        if not isinstance(value, dict):
            return value
        values = dict(value)
        for key in ('username', 'password'):
            reference = key + '_env'
            supplied = values.get(reference)
            if supplied and not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', supplied):
                values[key] = supplied
                values[reference] = None
        return values

    @model_validator(mode='after')
    def validate_enabled(self):
        if not self.status or not self.upload_web:
            return self
        from urllib.parse import urlsplit
        url = urlsplit(self.website_url or '')
        if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.fragment:
            raise ValueError('upload_ipa.website_url must be an HTTP or HTTPS URL without credentials')
        if url.scheme == 'http' and not self.allow_insecure_http_auth:
            raise ValueError('HTTP login requires allow_insecure_http_auth: true')
        if self.launcher_shortcut != ['option', 'space'] or self.new_window_shortcut not in (['command', 'n'], ['option', 'n']):
            raise ValueError('Unsupported Chrome shortcut')
        return self


class FlutterParameters(Model):
    build_ipa: BuildSettings = Field(default_factory=BuildSettings)
    xcode_distribution: DistributionSettings = Field(default_factory=DistributionSettings)
    upload_ipa: UploadSettings = Field(default_factory=lambda: UploadSettings(status=False))
    project_path: str | None = None
    main_file: str | None = Field(default=None, pattern=r'^main_(?:alpha|beta|prod)\.dart$')
    bundle_display_name: str | None = Field(default=None, min_length=1, max_length=100)
    product_bundle_identifier: str | None = Field(default=None, pattern=r'^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$')
    provisioning_profile_specifier: str | None = Field(default=None, min_length=1, max_length=200)
    code_sign_identity: str | None = Field(default=None, pattern=r'^iPhone (?:Developer|Distribution)$')
    offline_pub: bool = False
    allow_developer_network: bool = False
    build_timeout: int = Field(default=3600, ge=1, le=7200)
    dependency_timeout: int = Field(default=900, ge=1, le=3600)
    polling_interval: float = Field(default=1, ge=.2, le=10)
    pod_lock_delay: float = Field(default=1.5, ge=0, le=60)
    restore_on_success: bool = False
    restore_on_failure: bool = False

    @model_validator(mode='before')
    @classmethod
    def enabled_fields(cls, value):
        if not isinstance(value, dict):
            return value
        build = BuildSettings.model_validate(value.get('build_ipa', {}))
        dist = DistributionSettings.model_validate(value.get('xcode_distribution', {}))
        if build.status:
            return value
        shared = {'build_ipa', 'xcode_distribution', 'upload_ipa'}
        if dist.status:
            shared.update(('project_path', 'product_bundle_identifier'))
            if value.get('upload_ipa', {}).get('status') and not value['upload_ipa'].get('existing_ipa'):
                shared.add('bundle_display_name')
        elif value.get('upload_ipa', {}).get('status'):
            shared.update(('project_path', 'product_bundle_identifier'))
        return {k: v for k, v in value.items() if k in shared or k not in cls.model_fields}

    @model_validator(mode='after')
    def required_fields(self):
        saved = self.upload_ipa.status and self.upload_ipa.saved_ipa
        web = self.upload_ipa.status and self.upload_ipa.upload_web
        names = ['project_path'] if self.build_ipa.status or self.xcode_distribution.status or saved or web else []
        if self.build_ipa.status or self.xcode_distribution.status or saved or web:
            names.append('product_bundle_identifier')
        if self.build_ipa.status:
            names.extend(('bundle_display_name', 'main_file', 'provisioning_profile_specifier'))
        elif saved and self.xcode_distribution.status and not self.upload_ipa.existing_ipa:
            names.append('bundle_display_name')
        if saved and not self.xcode_distribution.status and not self.upload_ipa.existing_ipa:
            raise ValueError('upload_ipa.existing_ipa is required when Xcode distribution is disabled')
        if web and not saved and not self.upload_ipa.existing_ipa:
            raise ValueError('upload_ipa.existing_ipa is required when saved_ipa is disabled')
        for name in names:
            if not getattr(self, name):
                raise ValueError('Missing workflow parameter: ' + name)
        return self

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
        if self.parameters.code_sign_identity:
            desired['CODE_SIGN_IDENTITY[sdk=iphoneos*]'] = self.parameters.code_sign_identity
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

    def verify_xcode_archive(self, started=None):
        archive = self.path('build/ios/archive/Runner.xcarchive')
        info = self.path('build/ios/archive/Runner.xcarchive/Info.plist')
        if not archive.is_dir() or not info.is_file():
            raise AgentError('Runner.xcarchive or its Info.plist is missing')
        try:
            metadata = plistlib.loads(info.read_bytes())
            props = metadata['ApplicationProperties']
            created = metadata['CreationDate']
            if not isinstance(created, datetime):
                raise ValueError()
            created = created.replace(tzinfo=timezone.utc)
            if started is not None and min(created.timestamp(), info.stat().st_mtime) < int(started):
                raise AgentError('Archive predates the current build')
            if props['CFBundleIdentifier'] != self.parameters.product_bundle_identifier:
                raise AgentError('Archive bundle identifier differs from the requested application')
            apps_dir = archive / 'Products' / 'Applications'
            apps = list(apps_dir.glob('*.app'))
            if len(apps) != 1 or props['ApplicationPath'] != 'Applications/' + apps[0].name:
                raise AgentError('Archive application is missing or ambiguous')
            app_info = apps[0] / 'Info.plist'
            if not app_info.resolve().is_relative_to(archive.resolve()):
                raise AgentError('Archive application escapes archive directory')
            embedded = plistlib.loads(app_info.read_bytes())
            for key in ('CFBundleIdentifier', 'CFBundleShortVersionString', 'CFBundleVersion'):
                if not isinstance(props[key], str) or not props[key] or embedded.get(key) != props[key]:
                    raise AgentError('Archive and embedded application metadata disagree')
        except (OSError, KeyError, TypeError, ValueError, plistlib.InvalidFileException) as error:
            raise AgentError('Cannot read valid application metadata from Runner.xcarchive') from error
        return archive, {'bundle_id': props['CFBundleIdentifier'],
            'version': props['CFBundleShortVersionString'], 'build': props['CFBundleVersion'],
            'created': created.astimezone().strftime('%Y-%m-%d %H:%M')}

    def verify_ipa(self, started):
        if self.parameters.xcode_distribution.status:
            archive, identity = self.verify_xcode_archive(started)
            return {'verified': True, 'artifacts': [{'kind': 'xcarchive', 'path': str(archive), **identity}]}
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
