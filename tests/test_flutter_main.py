from pathlib import Path

import pytest

from local_agent.developer.flutter_files import FlutterParameters, FileController, UploadSettings
from local_agent.developer.flutter import definition
from local_agent.developer.flutter_main import NAMES, expressions, update_main_configuration
from local_agent.errors import AgentError


def test_legacy_web_config_uses_terminal_upload():
    settings = UploadSettings.model_validate({'status': True, 'saved_ipa': False,
        'export_directory': '/tmp',
        'website_url': 'http://example.test/login', 'username': 'old-user',
        'password': 'old-password', 'allow_insecure_http_auth': True,
        'launcher_shortcut': ['option', 'space'], 'new_window_shortcut': ['command', 'n'],
        'chrome_window_width': 1760, 'chrome_window_height': 960,
        'ui_delay': 1, 'navigation_retry_limit': 1})
    assert settings.upload_web_v2 is True
    parameters = FlutterParameters.model_validate({'build_ipa': {'status': False},
        'xcode_distribution': {'status': False}, 'upload_ipa': settings.model_dump(),
        'project_path': '/tmp', 'bundle_display_name': 'App',
        'product_bundle_identifier': 'com.example.app'})
    assert [step.id for step in definition(parameters).steps] == ['upload_web_v2']


def test_multiline_expression_and_comments():
    text = "// configuredApp = fake;\nfinal configuredApp = App(\n  value: 'a,b',\n);\n"
    assert [item[2] for item in expressions(text, 'configuredApp')] == ["App(\n  value: 'a,b',\n)"]


def test_main_update_validation_and_backup(tmp_path, monkeypatch):
    root = tmp_path / 'project'
    (root / 'lib/mains').mkdir(parents=True)
    (root / '.fvm/flutter_sdk/bin').mkdir(parents=True)
    (root / '.fvm/flutter_sdk/bin/dart').write_text('')
    old_block = '\n'.join('final ' + name + ' = old' + str(i) + ';' for i, name in enumerate(NAMES)) + '\n'
    old = old_block * 2
    new = '\n'.join('final ' + name + ' = App(\n  value: ' + str(i) + ',\n);' for i, name in enumerate(NAMES)) + '\n'
    (root / 'lib/main.dart').write_text(old)
    (root / 'lib/mains/main_prod.dart').write_text(new)
    parameters = FlutterParameters(project_path=str(root), main_file='main_prod.dart', bundle_display_name='App',
        product_bundle_identifier='com.example.app', provisioning_profile_specifier='Profile')
    files = FileController(parameters, tmp_path / 'backups')
    monkeypatch.setattr('local_agent.developer.flutter_main.subprocess.run',
        lambda *args, **kwargs: type('Result', (), {'returncode': 0})())

    class Client:
        bad = False

        def decide(self, messages, schema, guard, max_tokens=1024, think=None):
            assert 'old0' in messages[1]['content']
            assert think is False
            rows = []
            for name in NAMES:
                src = expressions(new, name)[0]
                for dst in expressions(old, name):
                    rows.append({'variable': name, 'original': dst[2], 'replacement':
                                 'invented' if self.bad else src[2], 'location': dst[0]})
            return {'replacements': rows}

    client = Client()
    client.bad = True
    with pytest.raises(AgentError):
        update_main_configuration(files, client, None)
    assert (root / 'lib/main.dart').read_text() == old
    assert not files.backups
    client.bad = False
    assert update_main_configuration(files, client, None)['verified']
    assert (root / 'lib/main.dart').read_text() == new * 2
    assert Path(files.backups['lib/main.dart']['backup']).read_text() == old


def test_missing_variable_and_invalid_selection(tmp_path):
    with pytest.raises(ValueError):
        FlutterParameters(project_path=str(tmp_path), main_file='../main_prod.dart', bundle_display_name='App',
            product_bundle_identifier='com.example.app', provisioning_profile_specifier='Profile')
    assert expressions('final configuredApp = 1;', 'serviceCodeTinder') == []


def test_ollama_timeout_keeps_destination_unchanged(tmp_path):
    root = tmp_path / 'project'
    (root / 'lib/mains').mkdir(parents=True)
    content = '\n'.join('final ' + name + ' = 1;' for name in NAMES)
    (root / 'lib/main.dart').write_text(content)
    (root / 'lib/mains/main_prod.dart').write_text(content)
    parameters = FlutterParameters(project_path=str(root), main_file='main_prod.dart', bundle_display_name='App',
        product_bundle_identifier='com.example.app', provisioning_profile_specifier='Profile')
    files = FileController(parameters, tmp_path / 'backups')

    class SlowClient:
        def decide(self, *args, **kwargs):
            raise TimeoutError()

    with pytest.raises(AgentError, match='Local Ollama timed out'):
        update_main_configuration(files, SlowClient(), None)
    assert (root / 'lib/main.dart').read_text() == content
    assert not files.backups
