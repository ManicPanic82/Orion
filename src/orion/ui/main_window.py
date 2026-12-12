"""The Orion Workstation main window.

The window is a client of a :class:`orion.state.provider.StateProvider`. It owns
presentation, navigation, and preference persistence only. It holds no task,
model, or permission logic; every piece of assistant state it renders arrives from
the provider (Core-backed in the shipped application, or an explicitly labelled
mock in tests and offline demos).

Lifecycle (ADR-009): closing the window hides it to the notification area. Only
the tray's Quit action or Ctrl+Q ends the process. When no system tray exists the
window closes normally, because trapping the user with no visible interface and no
way to quit would be worse than losing residency.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from orion import APP_NAME, PHASE_LABEL, __version__
from orion.config.settings import Settings, SettingsError, Severity
from orion.config.store import SettingsStore
from orion.navigation import DEFAULT_PAGE_ID, DESTINATIONS, destination
from orion.startup import StartupController
from orion.state.provider import StateProvider
from orion.ui.console_panel import ConsolePanel
from orion.ui.core_state_provider import CoreStateProvider
from orion.ui.pages.agent_activity import AgentActivityPage
from orion.ui.pages.approvals import ApprovalsPage
from orion.ui.pages.automation import AutomationPage
from orion.ui.pages.command_centre import CommandCentrePage
from orion.ui.pages.delegation import DelegationPage
from orion.ui.pages.experience_learning import ExperienceLearningPage
from orion.ui.pages.gaming import GamingPage
from orion.ui.pages.memory import MemoryPage
from orion.ui.pages.model_manager import ModelManagerPage
from orion.ui.pages.planned_page import PlannedPage
from orion.ui.pages.projects import ProjectsPage
from orion.ui.pages.resident_ai import ResidentAIChatPage
from orion.ui.pages.settings_page import SettingsPage
from orion.ui.pages.system_monitor import SystemMonitorPage
from orion.ui.pages.unavailable_page import UnavailablePage
from orion.ui.pages.voice import VoicePage
from orion.ui.pages.workflows import WorkflowsPage
from orion.ui.tray import TrayController
from orion.ui.viewmodels.agent_activity_vm import AgentActivityViewModel
from orion.ui.viewmodels.command_centre_vm import CommandCentreViewModel
from orion.ui.viewmodels.console_vm import ConsoleViewModel
from orion.ui.viewmodels.resident_ai_vm import ResidentAIViewModel
from orion.ui.viewmodels.resident_ai_voice_vm import ResidentAIVoiceViewModel
from orion.ui.viewmodels.service_lookup import (
    VOICE_SERVICE_NAMES,
    service_from_services,
    services_from_provider,
)
from orion.ui.widgets.mock_badge import MockBadge
from orion.ui.widgets.nav_item import NavItem

__all__ = ["MainWindow", "apply_persisted_voice"]

log = logging.getLogger(__name__)

_NAV_WIDTH = 236
_MIN_WIDTH = 1100
_MIN_HEIGHT = 720


def apply_persisted_voice(provider: object, settings: Settings) -> bool:
    """Restore the saved TTS voice and push-to-talk hotkey on the voice service."""
    voice_manager = service_from_services(services_from_provider(provider), VOICE_SERVICE_NAMES)
    applied = False
    setter = getattr(voice_manager, "set_tts_voice", None)
    if callable(setter):
        try:
            applied = bool(setter(settings.voice.tts_voice))
        except Exception:
            log.debug("could not apply the persisted TTS voice", exc_info=True)
    speed_setter = getattr(voice_manager, "set_tts_speed", None)
    if callable(speed_setter):
        try:
            speed_setter(settings.voice.tts_speed)
        except Exception:
            log.debug("could not apply the persisted speaking speed", exc_info=True)
    hotkey = settings.voice.push_to_talk_hotkey
    configure = getattr(voice_manager, "configure_hotkey", None)
    if hotkey and callable(configure):
        try:
            configure(hotkey)
        except Exception:
            log.debug("could not register the persisted push-to-talk hotkey", exc_info=True)
    return applied


class MainWindow(QMainWindow):
    """Top-level Operations Centre window."""

    def __init__(
        self,
        store: SettingsStore,
        settings: Settings,
        provider: StateProvider | None = None,
        startup: StartupController | None = None,
        startup_prompt: Callable[[], bool] | None = None,
        tray_available: Callable[[], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._settings = settings
        self._provider: StateProvider = provider or CoreStateProvider()
        try:
            services = getattr(self._provider, "services", None)
            conversation_manager = getattr(services, "conversation_manager", None)
            if conversation_manager is not None:
                conversation_manager.routing_enabled = settings.ui.auto_model_routing
        except (AttributeError, RuntimeError):
            # Remote providers deliberately do not expose in-process services.
            pass
        self._startup = startup
        self._startup_prompt = startup_prompt
        self._console = ConsoleViewModel()
        self._command_vm = CommandCentreViewModel(self._provider, self._console)
        self._shutdown_requested = False
        self._apply_persisted_voice()

        self._nav_buttons: dict[str, NavItem] = {}
        self._pages: dict[str, QWidget] = {}

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(_MIN_WIDTH, _MIN_HEIGHT)
        self._restore_geometry()

        self._build_ui()
        self._show_page(self._settings.navigation.active_page, persist=False)

        self._tray = TrayController(
            self,
            is_available=tray_available,
            notice_already_shown=settings.ui.tray_notice_shown,
            parent=self,
        )
        self._tray.quit_requested.connect(self.request_quit)
        self._tray.notice_shown.connect(self._on_tray_notice_shown)
        self._tray.installed.connect(self._on_tray_installed)
        self._tray.install()

        shortcut = QShortcut(QKeySequence("Ctrl+Q"), self)
        shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        shortcut.activated.connect(self.request_quit)

    # -- construction -----------------------------------------------------

    def _apply_persisted_voice(self) -> None:
        apply_persisted_voice(self._provider, self._settings)

    def _build_ui(self) -> None:
        central = QWidget(self)
        central.setObjectName("PageRoot")
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        layout.addWidget(self._build_nav_rail(central))

        content = QWidget(central)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        self._stack = QStackedWidget(content)
        self._build_pages()

        self._console_panel = ConsolePanel(self._console, self._settings.console, content)
        self._console_panel.expanded_changed.connect(self._on_console_expanded)
        self._console_panel.min_severity_changed.connect(self._on_console_severity)

        splitter = QSplitter(Qt.Orientation.Vertical, content)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._stack)
        splitter.addWidget(self._console_panel)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 0)
        self._splitter = splitter

        content_layout.addWidget(splitter)
        layout.addWidget(content, 1)

        self.setCentralWidget(central)

        status = self.statusBar()
        self._startup_label = QLabel("", status)
        self._startup_label.setObjectName("StartupStatusLabel")
        self._startup_label.setProperty("role", "muted")
        status.addPermanentWidget(self._startup_label)
        badge = MockBadge(status)
        badge.setObjectName("StatusBarMockBadge")
        self._mock_badge = badge
        status.addPermanentWidget(badge)
        # Show the MOCK marker only when the provider actually uses mock
        # components; a real provider must not be labelled as simulated.
        self._refresh_mock_badges()
        version = QLabel(f"v{__version__} · {PHASE_LABEL}", status)
        version.setProperty("role", "muted")
        status.addPermanentWidget(version)

    def _build_nav_rail(self, parent: QWidget) -> QWidget:
        rail = QWidget(parent)
        rail.setObjectName("NavRail")
        rail.setFixedWidth(_NAV_WIDTH)

        layout = QVBoxLayout(rail)
        layout.setContentsMargins(14, 18, 14, 14)
        layout.setSpacing(4)

        brand = QLabel("ORION", rail)
        brand.setObjectName("NavBrand")
        layout.addWidget(brand)

        brand_sub = QLabel("WORKSTATION", rail)
        brand_sub.setObjectName("NavBrandSub")
        layout.addWidget(brand_sub)

        divider = QFrame(rail)
        divider.setObjectName("Divider")
        divider.setFrameShape(QFrame.Shape.NoFrame)
        layout.addWidget(divider)
        layout.addSpacing(8)

        group = QButtonGroup(rail)
        group.setExclusive(True)

        for nav_destination in DESTINATIONS:
            item = NavItem(nav_destination, rail)
            item.clicked.connect(
                lambda _checked=False, page_id=nav_destination.id: self._show_page(page_id)
            )
            group.addButton(item)
            layout.addWidget(item)
            self._nav_buttons[nav_destination.id] = item

        layout.addStretch(1)

        nav_badge = MockBadge(rail)
        nav_badge.setObjectName("NavMockBadge")
        self._nav_mock_badge = nav_badge
        layout.addWidget(nav_badge)

        phase = QLabel(PHASE_LABEL, rail)
        phase.setProperty("role", "muted")
        phase.setWordWrap(True)
        layout.addWidget(phase)

        self._nav_group = group
        return rail

    def _build_pages(self) -> None:
        """Register page factories; pages are constructed on first navigation.

        Eager construction made every launch compose all fifteen pages,
        including System Monitor's PowerShell inventory and Resident AI's
        conversation bootstrap, even when the user never opened them.
        """
        self._page_factories: dict[str, Callable[[], QWidget]] = {
            nav.id: (lambda page_id=nav.id: self._create_page(page_id)) for nav in DESTINATIONS
        }

    def _ensure_page(self, page_id: str) -> QWidget:
        if page_id not in self._page_factories:
            page_id = DEFAULT_PAGE_ID
        page = self._pages.get(page_id)
        if page is None:
            page = self._page_factories[page_id]()
            self._stack.addWidget(page)
            self._pages[page_id] = page
        return page

    def _create_page(self, page_id: str) -> QWidget:
        nav_destination = destination(page_id)
        # A remote provider deliberately refuses direct service access; that
        # must not abort window construction.
        try:
            services = getattr(self._provider, "services", None)
        except (AttributeError, RuntimeError):
            services = None
        remote_mode = getattr(self._provider, "mode", None) == "remote"

        def _planned_or(page_id: str) -> QWidget:
            return PlannedPage(destination(page_id), self._stack)

        def _unavailable_or(page_id: str) -> QWidget:
            return UnavailablePage(
                destination(page_id),
                "This page needs in-process Orion Core services. Connect in embedded "
                "mode to view it; remote mode exposes only the Core API state.",
                self._stack,
            )

        for nav_destination in DESTINATIONS:
            if nav_destination.id != page_id:
                continue
            page: QWidget
            if nav_destination.id == "command_centre":
                command_page = CommandCentrePage(self._command_vm, self._stack)
                command_page.startup_status_changed.connect(self._on_startup_status)
                page = command_page
            elif nav_destination.id == "settings":
                page = SettingsPage(
                    self._store,
                    self._settings,
                    self._startup,
                    self._stack,
                    provider=self._provider,
                )
            elif nav_destination.id == "agent_activity":
                page = (
                    UnavailablePage(
                        destination(nav_destination.id),
                        "This page needs in-process Orion Core services; use Command Centre "
                        "for remote task status.",
                        self._stack,
                    )
                    if remote_mode
                    else AgentActivityPage(AgentActivityViewModel(self._provider), self._stack)
                )
            elif nav_destination.id == "resident_ai":
                page = (
                    ResidentAIChatPage(
                        ResidentAIViewModel(self._provider, self._console),
                        self._stack,
                        voice=ResidentAIVoiceViewModel.from_provider(self._provider),
                    )
                    if remote_mode or services is not None
                    else UnavailablePage(
                        destination(nav_destination.id),
                        "This page needs in-process Orion Core services; use Command Centre "
                        "to submit remote objectives.",
                        self._stack,
                    )
                )
            elif nav_destination.id == "system_monitor":
                page = (
                    SystemMonitorPage(services.hardware_manager, self._stack, services)
                    if services is not None
                    else _unavailable_or(nav_destination.id)
                )
            elif nav_destination.id == "model_manager":
                page = (
                    ModelManagerPage(
                        services.model_manager,
                        self._stack,
                        llama_server=getattr(services, "llama_server", None),
                        conversation_manager=services.conversation_manager,
                        settings=self._settings,
                        settings_store=self._store,
                    )
                    if services is not None
                    else _unavailable_or(nav_destination.id)
                )
            elif nav_destination.id == "projects":
                page = (
                    ProjectsPage(services.project_manager, parent=self._stack)
                    if services is not None
                    else _unavailable_or(nav_destination.id)
                )
            elif nav_destination.id == "memory":
                page = (
                    MemoryPage(getattr(services, "memory_manager", None), parent=self._stack)
                    if services is not None
                    else _unavailable_or(nav_destination.id)
                )
            elif nav_destination.id == "experience_learning":
                if services is not None:
                    page = ExperienceLearningPage(
                        services.experience_recorder,
                        services.learning_manager,
                        parent=self._stack,
                    )
                elif remote_mode and getattr(self._provider, "client", None) is not None:
                    from orion.ui.remote_learning import (
                        RemoteExperienceRecorder,
                        RemoteLearningGateway,
                    )

                    client = self._provider.client
                    page = ExperienceLearningPage(
                        RemoteExperienceRecorder(client),
                        RemoteLearningGateway(client),
                        parent=self._stack,
                        remote=True,
                    )
                else:
                    page = _unavailable_or(nav_destination.id)
            elif nav_destination.id == "approvals":
                page = ApprovalsPage(self._provider, parent=self._stack)
            elif nav_destination.id == "automation":
                page = AutomationPage(self._provider, parent=self._stack)
            elif nav_destination.id == "workflows":
                page = WorkflowsPage(self._provider, parent=self._stack)
            elif nav_destination.id == "voice":
                if services is not None:
                    page = VoicePage(self._provider, parent=self._stack)
                elif remote_mode and getattr(self._provider, "client", None) is not None:
                    from orion.ui.remote_voice import (
                        RemoteVoiceManager,
                        RemoteVoiceServices,
                    )
                    from orion.ui.viewmodels.voice_vm import VoiceViewModel

                    remote = RemoteVoiceManager(self._provider.client)
                    page = VoicePage(
                        view_model=VoiceViewModel(RemoteVoiceServices(remote)),
                        parent=self._stack,
                    )
                else:
                    page = _unavailable_or(nav_destination.id)
            elif nav_destination.id == "delegation":
                if services is not None:
                    page = DelegationPage(self._provider, parent=self._stack)
                elif remote_mode and getattr(self._provider, "client", None) is not None:
                    from orion.ui.remote_delegation import (
                        RemoteDelegationManager,
                        RemoteDelegationServices,
                    )
                    from orion.ui.viewmodels.delegation_vm import DelegationViewModel

                    remote = RemoteDelegationManager(self._provider.client)
                    page = DelegationPage(
                        view_model=DelegationViewModel(RemoteDelegationServices(remote)),
                        parent=self._stack,
                    )
                else:
                    page = _unavailable_or(nav_destination.id)
            elif nav_destination.id == "gaming":
                if services is not None:
                    page = GamingPage(self._provider, parent=self._stack)
                elif remote_mode and getattr(self._provider, "client", None) is not None:
                    from orion.ui.remote_gaming import (
                        RemoteGamingManager,
                        RemoteGamingServices,
                    )
                    from orion.ui.viewmodels.gaming_vm import GamingViewModel

                    remote = RemoteGamingManager(self._provider.client)
                    page = GamingPage(
                        view_model=GamingViewModel(RemoteGamingServices(remote, remote.session)),
                        parent=self._stack,
                    )
                else:
                    page = _unavailable_or(nav_destination.id)
            else:
                page = PlannedPage(nav_destination, self._stack)
            return page
        raise KeyError(f"unknown destination: {page_id}")

    # -- navigation -------------------------------------------------------

    def _show_page(self, page_id: str, *, persist: bool = True) -> None:
        if page_id not in self._page_factories:
            page_id = DEFAULT_PAGE_ID
        current = self._ensure_page(page_id)
        self._stack.setCurrentWidget(current)
        # Pages are constructed once and reused. Refresh on activation so that
        # work performed elsewhere in the app is visible when the user returns.
        refresh = getattr(current, "refresh", None)
        if callable(refresh):
            refresh()
        # Provider state can change after construction (a remote Core connects,
        # a model loads or fails), so re-evaluate the MOCK markers on activation.
        self._refresh_mock_badges()

        button = self._nav_buttons.get(page_id)
        if button is not None and not button.isChecked():
            button.setChecked(True)

        if self._settings.navigation.active_page != page_id:
            self._settings.navigation.active_page = page_id
            if persist:
                self._persist()

    def show_page(self, page_id: str) -> None:
        """Navigate to a destination by id. Unknown ids fall back to Command Centre."""
        self._show_page(page_id)

    def _provider_is_mock(self) -> bool:
        """Whether the provider reports mock components.

        A remote provider may need to query Core to answer; an unreachable or
        partially wired provider must never crash window construction or
        navigation, and must never be labelled MOCK by default.
        """
        try:
            return bool(getattr(self._provider, "is_mock", False))
        except Exception:  # noqa: BLE001 - presentation must survive a dead provider
            return False

    def _refresh_mock_badges(self) -> None:
        mock = self._provider_is_mock()
        for badge in (self._mock_badge, self._nav_mock_badge):
            badge.setVisible(mock)

    def _on_startup_status(self, text: str) -> None:
        """Show real Core startup progress in the status bar."""
        self._startup_label.setText(text)
        if text.startswith(("Orion Core ready", "Orion Core unavailable")):
            QTimer.singleShot(5000, lambda expected=text: self._clear_startup_status(expected))

    def _clear_startup_status(self, expected: str) -> None:
        # The window (and its status bar) may already be destroyed when the
        # delayed clear fires, e.g. a short-lived test window.
        try:
            if self._startup_label.text() == expected:
                self._startup_label.clear()
        except RuntimeError:
            return

    def current_page_id(self) -> str:
        current = self._stack.currentWidget()
        for page_id, page in self._pages.items():
            if page is current:
                return page_id
        return DEFAULT_PAGE_ID

    def nav_button(self, page_id: str) -> NavItem:
        return self._nav_buttons[page_id]

    def page(self, page_id: str) -> QWidget:
        if page_id not in self._page_factories:
            raise KeyError(page_id)
        return self._ensure_page(page_id)

    def built_page_ids(self) -> tuple[str, ...]:
        """Destinations constructed so far, in construction order."""
        return tuple(self._pages)

    @property
    def provider(self) -> StateProvider:
        """The authoritative state provider this window renders."""
        return self._provider

    def start_provider(self) -> None:
        """Connect to Core through the Command Centre's background worker.

        Command Centre drives the connection worker, so it must exist even when
        the user's last active page was a different destination: a lazy page must
        never mean a lazy Core.
        """
        page = self._ensure_page("command_centre")
        starter = getattr(page, "start_provider", None)
        if callable(starter):
            starter()

    def stop_provider(self) -> None:
        """Stop provider-owned services when the application quits."""
        stopper = getattr(self._provider, "stop", None)
        if callable(stopper):
            stopper()

    # -- console preference ----------------------------------------------

    def _on_console_expanded(self, expanded: bool) -> None:
        self._settings.console.expanded = expanded
        if expanded:
            height = max(self._settings.console.height, 120)
            total = max(self._splitter.height(), height + 200)
            self._splitter.setSizes([total - height, height])
        self._persist()

    def _on_console_severity(self, severity: object) -> None:
        if isinstance(severity, Severity):
            self._settings.console.min_severity = severity
            self._persist()

    # -- tray and lifecycle ----------------------------------------------

    @property
    def tray_installed(self) -> bool:
        return self._tray.available()

    @property
    def shutdown_requested(self) -> bool:
        return self._shutdown_requested

    @property
    def tray(self) -> TrayController:
        return self._tray

    def restore_from_tray(self) -> None:
        self._tray.restore_window()

    def request_quit(self) -> None:
        """End the process: persist, remove the icon, then quit."""
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        self._capture_geometry()
        self._persist()
        self._tray.shutdown()

        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _on_tray_notice_shown(self) -> None:
        if self._settings.ui.tray_notice_shown:
            return
        self._settings.ui.tray_notice_shown = True
        self._persist()

    def _on_tray_installed(self) -> None:
        """Keep the process alive once a tray exists to restore it from."""
        app = QApplication.instance()
        if app is not None:
            app.setQuitOnLastWindowClosed(False)

    def prompt_startup_if_needed(self) -> None:
        """Ask once, at first interactive launch, whether Orion should autostart.

        Deliberately *not* called from :meth:`closeEvent`: a modal dialog in the
        close path blocks application shutdown, because quitting closes the window
        and nothing can answer the dialog.
        """
        if self._startup is None or self._settings.startup.prompted:
            return

        prompt = self._startup_prompt or self._default_startup_prompt
        accepted = bool(prompt())

        self._settings.startup.prompted = True
        if accepted:
            self._startup.set_enabled(True)
        else:
            self._persist()

        settings_page = self._pages.get("settings")
        if isinstance(settings_page, SettingsPage):
            settings_page.refresh_startup()

    def _default_startup_prompt(self) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle("Start Orion at sign-in")
        box.setText("Start Orion when you sign in?")
        box.setInformativeText(
            "Orion will open in the notification area, so it is ready when you need it. "
            "You can change this later in Settings."
        )
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.Yes)
        return box.exec() == QMessageBox.StandardButton.Yes

    # -- geometry and persistence ----------------------------------------

    def _restore_geometry(self) -> None:
        window = self._settings.window
        width = max(int(window.width), _MIN_WIDTH)
        height = max(int(window.height), _MIN_HEIGHT)
        self.resize(width, height)

        if window.x is not None and window.y is not None:
            x, y = self._clamp_position(int(window.x), int(window.y), width, height)
            self.move(x, y)

        if window.maximized:
            self.setWindowState(self.windowState() | Qt.WindowState.WindowMaximized)

    @staticmethod
    def _clamp_position(x: int, y: int, width: int, height: int) -> tuple[int, int]:
        """Keep a restored window on a real screen."""
        candidate = QRect(x, y, width, height)
        for screen in QGuiApplication.screens():
            if screen.availableGeometry().intersects(candidate):
                return x, y

        primary = QGuiApplication.primaryScreen()
        if primary is None:  # pragma: no cover - headless fallback
            return x, y
        area = primary.availableGeometry()
        return (
            area.x() + max((area.width() - width) // 2, 0),
            area.y() + max((area.height() - height) // 2, 0),
        )

    def _capture_geometry(self) -> None:
        window = self._settings.window
        window.maximized = self.isMaximized()
        if not self.isMaximized():
            geometry = self.normalGeometry()
            window.width = geometry.width()
            window.height = geometry.height()
            window.x = geometry.x()
            window.y = geometry.y()

    def _persist(self) -> None:
        try:
            self._store.save(self._settings)
        except SettingsError as exc:
            log.warning("settings not saved: %s", exc)

    # -- Qt overrides -----------------------------------------------------

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        app = QApplication.instance()
        closing_down = bool(app is not None and app.closingDown())

        if self._shutdown_requested or closing_down or not self._tray.available():
            self._capture_geometry()
            self._persist()
            super().closeEvent(event)
            return

        self._capture_geometry()
        self._persist()
        event.ignore()
        self._tray.hide_window()

    # -- test helpers -----------------------------------------------------

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def settings_store(self) -> SettingsStore:
        return self._store

    @property
    def console_panel(self) -> ConsolePanel:
        return self._console_panel
