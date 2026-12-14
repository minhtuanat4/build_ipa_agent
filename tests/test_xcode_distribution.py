from types import SimpleNamespace as NS
from unittest.mock import Mock
import pytest

from local_agent.coordinates import CoordinateMapper
from local_agent.developer.flutter_files import DistributionSettings
from local_agent.developer.xcode_distribution import Distribution
from local_agent.errors import AgentError, DeadlineExceeded
from local_agent.models import Rect


def controller():
    return Distribution(NS(parameters=NS(xcode_distribution=DistributionSettings()),
                           agent=NS(executor=NS(computer=Mock())), context=NS(guard=Mock()),
                           metadata={'distribution_identity': {'build': '2'}}))


def test_progress_waits_before_each_capture():
    action = controller()
    events = []
    states = iter([('distribution', 'processing'), ('export_summary', 'completed')])
    action.guard.wait.side_effect = lambda seconds: events.append(seconds)
    def read(prompt):
        events.append('capture')
        screen, progress = next(states)
        return (NS(screen_state=screen, progress_state=progress),)
    action.read = read
    assert action.monitor_distribution_progress()['verified']
    assert events == [80, 'capture', 80, 'capture']


def test_timeout_prevents_capture():
    action = controller()
    action.guard.wait.side_effect = DeadlineExceeded()
    action.read = Mock()
    with pytest.raises(DeadlineExceeded):
        action.monitor_distribution_progress()
    action.read.assert_not_called()


def test_first_archive_mismatch_stops_before_distribution():
    action = controller()
    action.ui = Mock(side_effect=[(), (NS(archive_metadata={'build': '1'}),)])
    action.click = Mock()
    with pytest.raises(AgentError, match='identity'):
        action.select_archive_and_distribute()
    action.click.assert_called_once_with((), 'first_archive')


def test_click_rejects_box_outside_capture():
    action = controller()
    view = NS(target_elements=['distribute'], bounding_boxes={'distribute': Rect(x=.9,y=.5,width=.2,height=.1)})
    mapper = CoordinateMapper(Rect(x=0,y=0,width=100,height=100), 200, 200)
    with pytest.raises(AgentError):
        action.click((view, {}, mapper), 'distribute')
    action.computer.mouse.click.assert_not_called()


@pytest.mark.parametrize('build,dist', [(True, True), (True, False), (False, True), (False, False)])
def test_flutter_section_plan(build, dist):
    from local_agent.developer.flutter import FlutterParameters, definition
    values = dict(project_path='/unused', product_bundle_identifier='com.example.app',
                  build_ipa={'status':build}, xcode_distribution={'status':dist})
    if build:
        values.update(main_file='main_beta.dart', bundle_display_name='App', provisioning_profile_specifier='Profile')
    ids = [step.id for step in definition(FlutterParameters(**values)).steps]
    assert ('build_ipa' in ids) == build
    assert ('verify_ipa' in ids) == build
    assert ('open_xcode_archive' in ids) == dist
    if build and dist:
        assert ids.index('verify_ipa') < ids.index('open_xcode_archive')
    if not (build or dist):
        assert ids == []


def test_distribution_legacy_flag_and_conflict():
    assert DistributionSettings(enabled=False).status is False
    assert DistributionSettings().status is True
    with pytest.raises(ValueError):
        DistributionSettings(enabled=True, status=False)


@pytest.mark.parametrize('build', [True, False])
def test_archive_open_gate_without_current_build(tmp_path, build):
    from local_agent.developer.flutter_files import FileController
    action = controller()
    action.build.parameters.build_ipa = NS(status=build)
    action.build.parameters.project_path = str(tmp_path)
    action.build.files = FileController(action.build.parameters, tmp_path/'backups')
    with pytest.raises(AgentError, match='successful current' if build else 'missing'):
        action.open_xcode_archive()
    action.computer.applications.open_archive.assert_not_called()
