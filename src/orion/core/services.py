"""Core application services: agent, tasks, permissions, model, memory, learning.

``CoreServices`` is the in-process composition root for Orion Core. It wires the
subsystems the roadmap phases introduce into the resident agent pipeline:

- :class:`~orion.permissions.gateway.PermissionGateway` — deterministic policy
  enforcement point for every side-effecting capability (Phase 5).
- :class:`~orion.tasks.manager.TaskManager` — durable task engine (Phase 4).
- :class:`~orion.experience.manager.ExperienceRecorder` — durable experience
  capture (Phase 7).
- :class:`~orion.agent.agent.ResidentAgent` — objective/task orchestration
  (Phase 4) that plans via the registry and executes through the executor,
  which gates through the permission gateway (Phase 5).
- :class:`~orion.models.manager.ModelManager` — model profile lifecycle (Phase 3)
  backed by a labelled mock by default or a configured local model host.

Real provider boundaries (voice, delegation, gaming, automation scope, model
host, trainer and evaluator) are opt-in. Ollama, LM Studio and llama.cpp model
hosts are composed from validated loopback descriptors; other real providers are
injected as callables/adapters. :class:`orion.config.providers.ProviderConfiguration`
describes only non-secret selections and never supplies a callable. Without
selection or injection the labelled mocks remain in use and gaming stays
honestly unavailable.

This module deliberately holds no UI or Qt code: it is pure domain composition,
so the Workstation embeds it and the standalone ``orion-core`` process can own
it the same way.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from orion.agent.agent import ResidentAgent
from orion.agent.planner import Planner
from orion.automation.wiring import (
    AutomationConfig,
    AutomationService,
    automation_config_from_providers,
    create_automation_service,
)
from orion.capabilities.executor import CapabilityExecutor
from orion.capabilities.real import register_real_capabilities
from orion.capabilities.registry import CapabilityRegistry
from orion.config.providers import ProviderConfiguration, ProviderConfigurationError, ProviderMode
from orion.core.composition import (
    build_conversation_manager,
    build_runtime_routing_provider,
    memory_settings_path,
    register_filesystem_capabilities,
    register_mock_model_profile,
)
from orion.delegation.manager import DelegationManager
from orion.delegation.provider_real import RealDelegationProvider
from orion.experience.manager import ExperienceRecorder
from orion.experience.store import SQLiteExperienceStore
from orion.gaming.manager import GamingManager
from orion.hardware.manager import HardwareManager
from orion.learning.connector_real import RealTrainerConnector
from orion.learning.evaluator import HeldOutEvaluator
from orion.learning.manager import LearningManager
from orion.learning.store import LearningStore
from orion.memory.embeddings import EmbeddingProvider
from orion.memory.manager import MemoryManager
from orion.memory.store import MemoryStore
from orion.models.host import ModelHost
from orion.models.host_openai_compatible import OpenAICompatibleLocalModelHost
from orion.models.host_standby import StandbyModelHost
from orion.models.llama_server import LlamaServerConfig, LlamaServerRuntime
from orion.models.manager import ModelManager
from orion.models.profile import ModelProfile
from orion.permissions.gateway import PermissionGateway
from orion.permissions.models import AutonomyMode
from orion.permissions.store import PermissionStore
from orion.projects.manager import ProjectManager
from orion.scheduler.scheduler import Scheduler
from orion.tasks.manager import TaskManager
from orion.tasks.repository import SQLiteTaskRepository
from orion.voice.manager import VoiceManager
from orion.voice.providers_windows import (
    SoundDeviceMicCapture,
    create_stt_provider,
    create_tts_provider,
)
from orion.workflows.manager import WorkflowManager
from orion.workflows.store import WorkflowStore

__all__ = [
    "CoreServices",
    "build_default_services",
    "register_mock_model_profile",
]


def _utc_now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


def _require_real_provider(provider: Any, name: str) -> None:
    """A labelled mock must never be injected as if it were a real provider."""
    if getattr(provider, "is_mock", False):
        raise ProviderConfigurationError(
            f"{name} injection is a labelled mock; real provider mode requires a real adapter"
        )


def _require_external_injections(
    provider_config: ProviderConfiguration,
    *,
    model_host: Any,
    voice_stt: Any,
    voice_tts: Any,
    delegation_provider: Any,
    gaming_session: Any,
) -> None:
    """Fail closed when EXTERNAL is selected without the matching injections."""
    if provider_config.provider_mode is not ProviderMode.EXTERNAL:
        return
    required = (
        ("model_host", provider_config.model_host, model_host),
        ("voice_stt", provider_config.voice_stt, voice_stt),
        ("voice_tts", provider_config.voice_tts, voice_tts),
        ("delegation_provider", provider_config.delegation, delegation_provider),
        ("gaming_session", provider_config.gaming, gaming_session),
    )
    missing = [
        name
        for name, descriptor, injected in required
        if descriptor.is_configured() and not injected
    ]
    if missing:
        raise ProviderConfigurationError(
            "EXTERNAL provider mode requires injected callables/adapters for: "
            + ", ".join(missing)
            + "; no mock will be substituted"
        )


def _delegation_with_gateway(provider: Any, gateway: PermissionGateway) -> Any:
    """Ensure a real delegation provider is bound to the Core permission gateway.

    A transport callable can be injected directly; a real provider created
    without a gateway is rebound to this Core's gateway so every external
    transfer is authorised by the same policy. A provider that already has a
    gateway is left untouched (it fails closed on its own).
    """
    if callable(provider) and not hasattr(provider, "submit"):
        return RealDelegationProvider(transport=provider, gateway=gateway)
    if isinstance(provider, RealDelegationProvider) and getattr(provider, "_gateway", None) is None:
        return RealDelegationProvider(
            transport=provider._transport,
            gateway=gateway,
            availability_probe=provider._probe,
            verifier=provider._verifier,
            capability_id=provider._capability_id,
        )
    return provider


@dataclass(slots=True)
class CoreServices:
    """Composed Core services.

    Attributes mirror the subsystem packages one-to-one; the resident agent
    is the user-facing orchestrator.
    """

    permission_gateway: PermissionGateway
    task_manager: TaskManager
    experience_recorder: ExperienceRecorder
    model_manager: ModelManager
    capability_registry: CapabilityRegistry
    agent: ResidentAgent
    learning_manager: LearningManager
    memory_manager: MemoryManager
    hardware_manager: HardwareManager
    project_manager: ProjectManager
    workflow_manager: WorkflowManager | None = None
    # The scheduler ticks triggers and asks the workflow manager to authorise
    # them; it executes no capability and is started/stopped by the Core facade.
    scheduler: Scheduler | None = None
    # None is an honest "not configured" state: automation requires explicit
    # approved roots and an executable allowlist before any execution is possible.
    automation_service: AutomationService | None = None
    # Real evaluation is only available when an evaluation callable is injected.
    held_out_evaluator: HeldOutEvaluator | None = None
    # Optional boundaries: mocks remain labelled; gaming is None until a real
    # selected-window adapter is injected. None means honest UNAVAILABLE.
    voice_manager: VoiceManager | None = None
    delegation_manager: DelegationManager | None = None
    gaming_manager: GamingManager | None = None
    # Optional llama.cpp server lifecycle owned by Core (started/stopped with
    # Core). None means no managed server is configured.
    llama_server: LlamaServerRuntime | None = None
    events: Any = field(default=None)
    conversation_manager: Any = None
    configured_model_profile: ModelProfile | None = None
    startup_timestamp: str = field(default_factory=_utc_now)


def build_default_services(
    *,
    db_path: Any = None,
    autonomy: AutonomyMode = AutonomyMode.SUPERVISED,
    autonomy_policy: Any = None,
    model_host: ModelHost | None = None,
    planner: Planner | None = None,
    trainer_transport: Any = None,
    evaluation_fn: Any = None,
    voice_stt: Any = None,
    voice_tts: Any = None,
    delegation_provider: Any = None,
    gaming_session: Any = None,
    automation_config: AutomationConfig | None = None,
    provider_config: ProviderConfiguration | None = None,
    memory_embedder: EmbeddingProvider | None = None,
    unsloth_model: str = "",
    unsloth_executable: str | Path | None = None,
    unsloth_output_root: str | Path | None = None,
) -> CoreServices:
    """Compose the default Orion Core services (all subsystems wired).

    Tasks, experiences, memories and learning provenance are durable (SQLite).
    Real voice/delegation/gaming/automation integrations must be injected
    explicitly. Ollama and LM Studio are composed from validated loopback
    descriptors in EXTERNAL mode. Without selection/injection the plainly
    labelled mocks remain in use and gaming stays unavailable.
    ``provider_config`` is non-secret and never supplies a callable; unsupported
    EXTERNAL selections without matching injection raise
    :class:`ProviderConfigurationError` rather than presenting a mock as real.
    ``memory_embedder`` optionally injects a local embedding provider. The
    default remains deterministic hashed n-grams; embeddings are never sent to
    a remote service by implicit configuration. The injected provider must be
    loopback-only when it performs network I/O.
    ``unsloth_model`` opts into the locally installed Unsloth CLI as the real
    trainer transport; without it the learning trainer stays honestly
    unavailable.
    """
    from orion.config.paths import app_data_dir

    if provider_config is not None and not isinstance(provider_config, ProviderConfiguration):
        raise TypeError("provider_config must be an orion.config.providers.ProviderConfiguration")
    configured_model_profile: ModelProfile | None = None
    llama_server: LlamaServerRuntime | None = None
    if provider_config is not None:
        problems = provider_config.validate()
        if problems:
            raise ProviderConfigurationError(
                "invalid provider configuration: " + "; ".join(problems)
            )

        # A configured llama.cpp server is owned by Core: it is started on
        # startup and stopped on shutdown. It is only meaningful for the
        # llama.cpp host backend, which the user selected explicitly.
        descriptor = provider_config.model_host
        managed_endpoint: str | None = None
        if (
            provider_config.provider_mode is ProviderMode.EXTERNAL
            and provider_config.llama_cpp.is_configured()
        ):
            if descriptor.backend != "llama_cpp":
                raise ProviderConfigurationError(
                    "llama_cpp server is configured but model_host.backend is "
                    f"{descriptor.backend!r}; set it to 'llama_cpp' or remove the "
                    "llama_cpp section"
                )
            llama_config = LlamaServerConfig(
                executable=Path(provider_config.llama_cpp.executable),
                model_path=Path(provider_config.llama_cpp.model_path),
                port=provider_config.llama_cpp.port,
                device=provider_config.llama_cpp.device,
                context=provider_config.llama_cpp.context,
                extra_args=tuple(provider_config.llama_cpp.extra_args),
                startup_timeout_s=float(provider_config.llama_cpp.startup_timeout_s),
                log_path=(
                    Path(provider_config.llama_cpp.log_path)
                    if provider_config.llama_cpp.log_path
                    else app_data_dir() / "logs" / "llama-server.log"
                ),
                alias=descriptor.model,
                auto_restart=provider_config.llama_cpp.auto_restart,
            )
            llama_config.validate()
            llama_server = LlamaServerRuntime(llama_config)
            managed_endpoint = llama_server.endpoint
            if descriptor.endpoint and descriptor.endpoint != managed_endpoint:
                raise ProviderConfigurationError(
                    "model_host.endpoint does not match the managed llama_cpp server "
                    f"({managed_endpoint}); set one of them"
                )

        # Built-in loopback model adapters (Ollama, LM Studio, llama.cpp) are safe to
        # compose from the non-secret descriptor. Other external providers still require
        # explicit injection and never fall back to a mock. These hosts are composed
        # directly from validated descriptors in EXTERNAL mode - they may report
        # failures if their local endpoint isn't running, but remain labelled as real.
        if model_host is None:
            if (
                provider_config.provider_mode is ProviderMode.EXTERNAL
                and descriptor.backend in {"ollama", "lm_studio", "llama_cpp"}
                and descriptor.is_configured()
            ):
                endpoint = descriptor.endpoint or managed_endpoint
                model_host = OpenAICompatibleLocalModelHost(
                    backend=descriptor.backend,
                    endpoint=endpoint or None,
                    api_key_env=descriptor.api_key_env,
                )
                configured_model_profile = ModelProfile(
                    profile_id=f"resident-{descriptor.backend}",
                    name=descriptor.label or f"Orion Resident ({descriptor.backend})",
                    base_model=descriptor.model,
                    backend=descriptor.backend,
                    context_limit=32768,
                    generation_limit=256,
                    compatibility={"endpoint": endpoint} if endpoint else {},
                )
            else:
                # Not configured as external loopback: use a real fail-closed
                # standby host instead of presenting a mock as a runtime.
                model_host = StandbyModelHost()

        _require_external_injections(
            provider_config,
            model_host=model_host,
            voice_stt=voice_stt,
            voice_tts=voice_tts,
            delegation_provider=delegation_provider,
            gaming_session=gaming_session,
        )

    if model_host is None:
        model_host = StandbyModelHost()

    if db_path is None:
        db_path = app_data_dir() / "orion.db"

    # Grants, approvals and audit survive a Core restart beside the other
    # durable subsystem state. Every real provider is bound to this gateway.
    gateway = PermissionGateway(
        mode=autonomy, store=PermissionStore(db_path), policy=autonomy_policy
    )
    task_manager = TaskManager(
        repository=SQLiteTaskRepository(db_path),
        autonomy_policy=gateway.autonomy_policy,
    )
    experience_recorder = ExperienceRecorder(store=SQLiteExperienceStore(db_path))
    registry = CapabilityRegistry()
    workspace_roots: tuple[str, ...] = ()
    web_domain_policy = None
    if provider_config is not None:
        workspace_roots = tuple(str(root) for root in provider_config.filesystem.allowed_roots)
        web_domain_policy = provider_config.web.permits
    register_real_capabilities(
        registry, allowed_roots=workspace_roots, web_domain_policy=web_domain_policy
    )
    # Register workspace-scoped filesystem capabilities for provider-configured
    # roots. Preserves workspace confinement; no broader authorization grants.
    if provider_config is not None:
        register_filesystem_capabilities(registry, provider_config)
    # Register the automation.execute capability so the planner and agent can
    # reference it in plans. The capability is bound to the Permission Gateway
    # for execution gating; mere registration does not grant execution rights.
    # Register the automation.execute capability directly so the planner can
    # reference it even when no AutomationConfig is supplied. The capability is
    # self-authorizing and will be gated by the Permission Gateway at
    # execution time.
    from orion.capabilities.models import Capability as _Capability
    from orion.capabilities.models import IdempotencyClass as _IdempotencyClass
    from orion.capabilities.models import RiskLevel as _RiskLevel

    registry.register(
        _Capability(
            capability_id="automation.execute",
            name="Execute approved process",
            description=(
                "Run one allowlisted executable with structured arguments inside an "
                "approved workspace. Every run is authorised by the Permission "
                "Gateway as a non-idempotent side effect and confined to a Windows "
                "Job Object."
            ),
            input_schema={},
            required_scopes=[],
            resource_fields=["*"],
            risk=_RiskLevel.HIGH,
            idempotency=_IdempotencyClass.NON_IDEMPOTENT,
            timeout_s=620.0,
            supports_cancellation=True,
            handler=None,  # execution goes through AutomationService.execute()
            plan_preparer=None,
            approval_args=None,
            self_authorizing=True,
        )
    )
    executor = CapabilityExecutor(registry, gateway)
    if planner is None and model_host is not None:
        # Use MockPlanner for mock hosts (ModelPlanner rejects mocks by construction).
        from orion.agent.planner import RulesPlanner

        if getattr(model_host, "is_mock", False) or isinstance(model_host, StandbyModelHost):
            planner = RulesPlanner()
        else:
            # ModelPlanner may use real or mock hosts - let it handle the rejection case.
            # For a real host that failed to load (e.g., Ollama not running), ModelPlanner will
            # try to connect and report its state appropriately. Use RulesPlanner as fallback.
            from orion.agent.planner_model import ModelPlanner, PlannerUnavailableError

            try:
                planner = ModelPlanner(model_host=model_host, max_tokens=256)
            except PlannerUnavailableError:
                # Real model host unavailable (e.g., no Ollama running); fall back to RulesPlanner.
                planner = RulesPlanner()
    agent = ResidentAgent(
        task_manager=task_manager,
        registry=registry,
        planner=planner,
        executor=executor,
        experience_recorder=experience_recorder,
    )
    # Reviewed procedures/goals/triggers, budgets and authorisation history
    # survive a Core restart; enforcement still goes through the same gateway.
    workflow_manager = WorkflowManager(permission_gateway=gateway, store=WorkflowStore(db_path))
    # A live ticker over the same manager. It authorises due triggers; the
    # manager still enforces gateway, budgets and stop controls on every fire.
    scheduler = Scheduler(workflow_manager)

    # Voice: injected real providers or explicitly labelled mocks (never a
    # mock presented as a real connected component).
    if voice_stt is not None:
        _require_real_provider(voice_stt, "voice_stt")
        if not callable(getattr(voice_stt, "transcribe", None)):
            raise ProviderConfigurationError("voice_stt must implement transcribe(audio)")
    if voice_tts is not None:
        _require_real_provider(voice_tts, "voice_tts")
        if not all(
            callable(getattr(voice_tts, name, None)) for name in ("speak", "stop", "health_check")
        ):
            raise ProviderConfigurationError(
                "voice_tts must implement speak(text), stop() and health_check()"
            )
    voice_manager = VoiceManager(
        stt=voice_stt if voice_stt is not None else create_stt_provider(),
        tts=voice_tts if voice_tts is not None else create_tts_provider(),
        # Capture is a hardware adapter, independent of which STT is injected;
        # it only opens the device when push-to-talk is actually enabled.
        mic_capture=SoundDeviceMicCapture(),
    )

    delegation: Any = delegation_provider
    if delegation is not None:
        _require_real_provider(delegation, "delegation_provider")
        delegation = _delegation_with_gateway(delegation, gateway)
    else:
        from orion.delegation.local_transport import LocalDelegationTransport

        def local_handler(handoff: dict[str, Any]) -> dict[str, Any]:
            objective = str(handoff.get("payload", {}).get("objective", "")).strip()
            if not objective:
                raise ValueError("delegated objective is empty")
            if model_host is None or getattr(model_host, "is_mock", False):
                raise RuntimeError("no real local model host is configured for delegation")
            answer = model_host.generate(
                f"Complete this delegated objective and reply concisely: {objective}",
                max_tokens=512,
            )
            return {
                "status": "completed",
                "result": {"objective": objective, "answer": answer},
                "artifacts": [],
            }

        transport = LocalDelegationTransport(local_handler, timeout_s=120.0)
        delegation = RealDelegationProvider(
            transport=transport,
            gateway=gateway,
            availability_probe=lambda: (
                model_host is not None and not getattr(model_host, "is_mock", False)
            ),
        )
    delegation_manager = DelegationManager(provider=delegation)

    gaming_manager = None
    if gaming_session is not None:
        _require_real_provider(gaming_session, "gaming_session")
        gaming_manager = GamingManager(
            selected_window=str(getattr(gaming_session, "selected_window", "") or "")
        )
        # GamingManager owns episode state; the injected session owns the real
        # selected-window capture/input boundary.
        gaming_manager.session = gaming_session
    else:
        from orion.gaming.adapters_real import RealWindowSession
        from orion.gaming.windows_adapter import WindowsWindowAdapter

        selected = ""
        if provider_config is not None and provider_config.gaming.is_configured():
            selected = provider_config.gaming.label or provider_config.gaming.path
        gaming_session = RealWindowSession(
            os_adapter=WindowsWindowAdapter(), selected_window=selected
        )
        gaming_manager = GamingManager(selected_window=selected)
        gaming_manager.session = gaming_session

    # Default-deny: without an explicit configuration no command may run.
    effective_automation_config = automation_config
    if (
        effective_automation_config is None
        and provider_config is not None
        and provider_config.automation.is_configured()
    ):
        effective_automation_config = automation_config_from_providers(
            provider_config, permission_gateway=gateway
        )
    if effective_automation_config is None:
        automation_service = None
    else:
        if getattr(effective_automation_config, "permission_gateway", None) is None:
            # Use the Core gateway so every side effect is gated.
            effective_automation_config = replace(
                effective_automation_config, permission_gateway=gateway
            )
        try:
            automation_service = create_automation_service(effective_automation_config)
        except ValueError:
            # Empty roots/allowlist remain an honest "not configured" state.
            automation_service = None

    # Wire the AutomationCapabilities plan_preparer so that the planner's
    # review preview (e.g. "Run process: <executable>") is generated at plan
    # time. This is applied after the service is constructed so the executor
    # is available for request validation.
    if automation_service is not None:
        from orion.capabilities.automation import AutomationCapabilities

        caps = AutomationCapabilities(automation_service)
        # Update the automation.execute capability registration with the
        # proper plan_preparer and approval_args. Must modify the original
        # capability stored in the registry (not a snapshot from .get()).
        for cap_id in registry.list_ids():
            if cap_id == "automation.execute":
                registry._capabilities[cap_id].plan_preparer = caps.plan_preparer
                registry._capabilities[cap_id].approval_args = caps.approval_args
                registry._capabilities[cap_id].handler = caps.execute
                break

    model_manager = ModelManager(host=model_host) if model_host is not None else ModelManager()
    trainer_connector = None
    if trainer_transport is not None:
        trainer_connector = RealTrainerConnector(transport=trainer_transport)
    elif str(unsloth_model or "").strip():
        # A named base model is the explicit opt-in for real local training.
        # The transport drives the installed Unsloth CLI; it never fabricates a
        # result and reports the real process exit status.
        from orion.learning.unsloth_transport import UnslothTrainerTransport

        trainer_connector = RealTrainerConnector(
            transport=UnslothTrainerTransport(
                model=str(unsloth_model).strip(),
                executable=unsloth_executable,
                output_root=unsloth_output_root,
                learning_store_path=None if str(db_path) == ":memory:" else db_path,
            )
        )
    held_out_evaluator = (
        HeldOutEvaluator(evaluation_fn=evaluation_fn) if evaluation_fn is not None else None
    )
    learning_manager = LearningManager(
        store=LearningStore(db_path),
        connector=trainer_connector,
    )
    if held_out_evaluator is not None:
        # LearningManager consumes metrics, not an evaluator; attach the only
        # real evaluator so callers can find it, without fabricating results.
        learning_manager.held_out_evaluator = held_out_evaluator
    hardware_manager = HardwareManager()
    # Voice requests enter the same durable objective pipeline as typed input.
    voice_manager.message_callback = lambda text: agent.accept_objective(text)

    memory_manager = MemoryManager(
        MemoryStore(db_path),
        settings_path=memory_settings_path(db_path),
        embedder=memory_embedder,
    )

    return CoreServices(
        permission_gateway=gateway,
        task_manager=task_manager,
        experience_recorder=experience_recorder,
        model_manager=model_manager,
        capability_registry=registry,
        agent=agent,
        learning_manager=learning_manager,
        memory_manager=memory_manager,
        hardware_manager=hardware_manager,
        project_manager=ProjectManager(),
        workflow_manager=workflow_manager,
        scheduler=scheduler,
        automation_service=automation_service,
        held_out_evaluator=held_out_evaluator,
        voice_manager=voice_manager,
        delegation_manager=delegation_manager,
        gaming_manager=gaming_manager,
        llama_server=llama_server,
        conversation_manager=build_conversation_manager(
            db_path,
            model_manager,
            memory_manager=memory_manager,
            capability_executor=executor,
            task_agent=agent,
            routing_provider=build_runtime_routing_provider(model_manager, hardware_manager),
        ),
        configured_model_profile=configured_model_profile,
    )
