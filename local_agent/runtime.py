from .conditions import ConditionEvaluator
from .control import ExecutionGuard
from .decision import RuleBasedDecisionEngine
from .detection import UIElementDetector
from .executor import ActionExecutor
from .observation import ScreenObserver
from .orchestrator import AgentOrchestrator
from .recovery import ErrorRecoveryManager
from .reporting import Reporter
from .safety import SafetyPolicy
from .semantic_tools import SemanticTools
from .tasks import TaskManager
from .tools import build_registry
from .verification import ActionVerifier
from .vision import AppleVisionOCR, ComputerVision, NullOCR, TesseractOCR


def create_runtime(config, *, computer=None, ocr=None, confirm=None, task=None, engine=None):
    if task is not None and "flutter_ipa" in task.variables:
        # IPA does not inherit the general desktop OCR default. Other tasks
        # continue to use their existing observation configuration.
        if 'enabled' not in config.ocr.model_fields_set:
            config = config.model_copy(update={'ocr': config.ocr.model_copy(update={'enabled': False, 'required': False})})
        if 'require_start_confirmation' not in config.execution.model_fields_set:
            config = config.model_copy(update={'execution': config.execution.model_copy(update={'require_start_confirmation': True})})
    dry_run = config.execution.dry_run
    if task is not None:
        task.max_steps = min(task.max_steps, config.agent.max_steps)
        task.timeout = min(task.timeout, config.agent.timeout)
    if computer is None:
        if dry_run:
            from .platforms.mock import MockComputerController
            computer = MockComputerController()
        else:
            from .platforms.macos import MacOSComputerController
            computer = MacOSComputerController(config.automation)
    guard = ExecutionGuard(min(config.agent.timeout, task.timeout) if task else config.agent.timeout)
    computer.bind_guard(guard)
    if ocr is None:
        ocr = {"apple_vision": AppleVisionOCR, "tesseract": TesseractOCR, "none": NullOCR}[config.ocr.provider]()
    observer = ScreenObserver(computer, ocr, config)
    detector = UIElementDetector(ComputerVision(), config.ocr.confidence_threshold, config.observation.enable_template_matching)
    evaluator = ConditionEvaluator(detector)
    registry = build_registry(computer, guard)
    semantic = SemanticTools(registry, computer, observer, detector, guard)
    safety = SafetyPolicy(config, confirm)
    executor = ActionExecutor(registry, computer, safety, guard, dry_run=dry_run, target_resolver=semantic.prepare_target)
    decision = engine or RuleBasedDecisionEngine(evaluator)
    startup_warnings = []
    if engine is None and config.agent.default_engine == "local_ai" and not dry_run:
        # This is the sole optional-module import boundary.
        try:
            from .optional.decision import LocalAIDecisionEngine
            decision = LocalAIDecisionEngine(config.local_ai, config.network, registry, decision)
        except ImportError:
            # The deterministic core remains functional when the optional directory is removed.
            startup_warnings.append("Optional AI module is missing; using deterministic rules")
    reporter = Reporter(config.reporting.output_directory, save_screenshots=config.execution.save_screenshots,
                        log_directory=config.logging.directory, log_level=config.logging.level)
    orchestrator = AgentOrchestrator(TaskManager(), observer, decision, registry, executor,
        ActionVerifier(evaluator), ErrorRecoveryManager(registry), safety, reporter, evaluator,
        history_limit=config.agent.history_limit)
    orchestrator.verifier.registry = registry
    if task and "flutter_ipa" in task.variables:
        if not config.features.developer_automation.enabled:
            from .errors import AgentError
            raise AgentError("Flutter workflow requires features.developer_automation.enabled")
        from .developer.flutter import FlutterBuild, FlutterParameters
        extension = FlutterBuild(FlutterParameters.model_validate(task.variables["flutter_ipa"]), orchestrator, config)
        extension.register()
        orchestrator.extension = extension
    orchestrator.initial_warnings = startup_warnings
    return orchestrator
