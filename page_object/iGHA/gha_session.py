"""Session Page Object managing iGHA lifecycle and aggregating all sub-page objects."""
from contextlib import contextmanager
import threading
import time
import tomllib
from typing import Any, Dict, Iterator, List, Optional, Tuple
from appium import webdriver
from appium.options.common import AppiumOptions
from appium.webdriver.common.appiumby import AppiumBy
from appium.webdriver.webdriver import WebDriver
from common import constants
from common.base_page import BasePage
from utils.cambrionix_utils import CambrionixUtils
from page_object.iGHA.gha_account_picker import GHAAccountPicker
from page_object.iGHA.gha_add_device_page import GHAAddDevicePage
from page_object.iGHA.gha_add_page import GHAAddPage
from page_object.iGHA.gha_adjust_your_mic_settings import GHAAdjustYourMicSettingsPage
from page_object.iGHA.gha_camera_activated_page import GHACameraActivatedPage
from page_object.iGHA.gha_camera_live_page import GHACameraLivePage
from page_object.iGHA.gha_choose_whether_you_want_to_turn_on_video_history import (
    GHAChooseWhetherYouWantToTurnOnVideoPage,
)
from page_object.iGHA.gha_commission_flow import GHACommissioningPageObject
from page_object.iGHA.gha_connect_device_to_google_account_page import \
    GHAConnectDeviceToGoogleAccountPage
from page_object.iGHA.gha_device_page import GHADevicePage
from page_object.iGHA.gha_device_setting_page import GHADeviceSettingPage
from page_object.iGHA.gha_enter_pairing_code_page import GHAEnterPairingCodePage
from page_object.iGHA.gha_exceptions import OOBEInternalErrorException
from page_object.iGHA.gha_familiar_face_detection_page import GHAFamiliarFaceDetectionPage
from page_object.iGHA.gha_help_improve_camera_device_page import GHAHelpImproveCameraDevicePage
from page_object.iGHA.gha_home_page import GHAHomePage
from page_object.iGHA.gha_partner_notifications_page import GHAPartnerNotificationsPage
from page_object.iGHA.gha_privacy_guidelines_page import GHAPrivacyGuidelinesPage
from page_object.iGHA.gha_setting_page import GHASettingsPage
from page_object.iGHA.gha_setup_device_page import GHASetUpDevicePage
from page_object.iGHA.gha_single_device_found_page import GHASingleDeviceFoundPage
from page_object.iGHA.gha_stay_in_the_know_page import GHAStayInTheKnowPage
from page_object.iGHA.gha_tab_page import GHATabPage
from page_object.iGHA.gha_watch_setup_video_page import GHAWatchSetupVideoPage
from page_object.iGHA.gha_where_is_this_device_page import GHAWhereIsThisDevicePage
from page_object.iGHA.gha_you_should_now_see_live_video_page import GHAYouShouldNowSeeLiveVideoPage
from page_object.iGHA.gha_your_camera_device_is_ready_page import GHAYourCameraDeviceIsReadyPage
from selenium.common.exceptions import (
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.actions import interaction
from selenium.webdriver.common.actions.action_builder import ActionBuilder
from selenium.webdriver.common.actions.pointer_input import PointerInput
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from utils import logging_utils
from utils.camera_reset_utils import DeviceResetUtils

Locator = Tuple[str, str]
IOS_PREDICATE_BY = getattr(AppiumBy, "IOS_PREDICATE", "-ios predicate string")


class GHASession:
    """Central entry point managing iGHA application lifecycle and sub-page objects."""
    EMERGENCY_REMOVE_ATTEMPTS = 2
    ADD_DEVICE_PAGE_TIMEOUT_SECONDS = 25.0
    ADD_DEVICE_MAX_REENTRIES = 2
    ADD_DEVICE_POLL_INTERVAL_SECONDS = 0.4
    WDA_ERROR_SIGNATURES = (
        "ECONNREFUSED",
        "Could not proxy command to the remote server",
        "socket hang up",
        "A session is either terminated or not started",
        "invalid session id",
        "NoSuchDriverError",
    )

    GRID_VIEW_LOCATORS: Tuple[Locator, ...] = (
        (AppiumBy.ACCESSIBILITY_ID, "deviceTileGridCollectionView"),
        (IOS_PREDICATE_BY, 'type == "XCUIElementTypeCollectionView" AND visible == 1'),
        (IOS_PREDICATE_BY, 'type == "XCUIElementTypeScrollView" AND visible == 1'),
    )

    SINGLE_DEVICE_NAV_BAR_LOCATOR: Locator = (
        AppiumBy.IOS_CLASS_CHAIN,
        '**/XCUIElementTypeNavigationBar[`name CONTAINS "SingleDeviceFoundView"`]',
    )

    SINGLE_DEVICE_SUBTITLE_LOCATOR: Locator = (
        IOS_PREDICATE_BY,
        '(name IN {"Header_subtitle", "Header_rootView"} OR type == "XCUIElementTypeStaticText") AND '
        '(label CONTAINS[c] "This device was detected nearby" OR value CONTAINS[c] "This device was detected nearby")',
    )

    SINGLE_DEVICE_NEXT_BTN_LOCATORS: Tuple[Locator, ...] = (
        (AppiumBy.IOS_CLASS_CHAIN,
         '**/XCUIElementTypeButton[`name == "Footer_actionBar" AND label == "Next"`]'),
        (IOS_PREDICATE_BY,
         'type == "XCUIElementTypeButton" AND (label == "Next" OR name == "Next")'),
        (AppiumBy.ACCESSIBILITY_ID, "Next"),
    )

    DIFFERENT_DEVICE_BTN_LOCATORS: Tuple[Locator, ...] = (
        (
            AppiumBy.IOS_CLASS_CHAIN,
            '**/XCUIElementTypeButton[`name == "Footer_actionBar" AND label == "Set up a different device"`]',
        ),
        (
            IOS_PREDICATE_BY,
            'type == "XCUIElementTypeButton" AND '
            '(label CONTAINS[c] "Set up a different device" OR name CONTAINS[c] "Set up a different device")',
        ),
        (AppiumBy.ACCESSIBILITY_ID, "Set up a different device"),
    )

    NEARBY_DEVICES_PAGE_LOCATORS: Tuple[Locator, ...] = (
        (
            AppiumBy.IOS_CLASS_CHAIN,
            '**/XCUIElementTypeNavigationBar[`name CONTAINS "MultipleDevicesFoundView"`]',
        ),
        (
            IOS_PREDICATE_BY,
            '(name IN {"Header_title", "Header_rootView", "header_rootView"} OR type == "XCUIElementTypeStaticText") '
            'AND (label CONTAINS[c] "Set up nearby devices" OR value CONTAINS[c] "Set up nearby devices")',
        ),
        (
            IOS_PREDICATE_BY,
            '(name IN {"Header_subtitle", "Header_rootView"} OR type == "XCUIElementTypeStaticText") '
            'AND (label CONTAINS[c] "devices were detected nearby" OR value CONTAINS[c] "devices were detected nearby")',
        ),
        (
            IOS_PREDICATE_BY,
            'type == "XCUIElementTypeButton" AND name == "image-title-subtitle" AND visible == 1',
        ),
    )

    DEVICE_ID_TEXT_LOCATOR: Locator = (
        IOS_PREDICATE_BY,
        'type == "XCUIElementTypeStaticText" AND label MATCHES "^[0-9]+:[0-9]+:[0-9]+$"',
    )

    ADD_A_DEVICE_PAGE_LOCATORS: Tuple[Locator, ...] = (
        (
            IOS_PREDICATE_BY,
            '(type IN {"XCUIElementTypeStaticText", "XCUIElementTypeNavigationBar", "XCUIElementTypeOther"} '
            'OR name IN {"Header_title", "Header_rootView", "HeaderView_headlineLabel"}) AND '
            '(label CONTAINS[c] "Add a device" OR value CONTAINS[c] "Add a device" OR name CONTAINS[c] "Add a device" '
            'OR label CONTAINS[c] "Add device" OR value CONTAINS[c] "Add device" '
            'OR label CONTAINS[c] "Choose a device" OR value CONTAINS[c] "Choose a device" '
            'OR label CONTAINS[c] "What are you setting up" OR value CONTAINS[c] "What are you setting up" '
            'OR label CONTAINS[c] "Looking for devices" OR value CONTAINS[c] "Looking for devices")',
        ),
        (
            AppiumBy.ACCESSIBILITY_ID,
            getattr(constants, "GHA_ADD_PAGE_DEVICE_BTN_ACCESSIBILITY_ID",
                    "preferenceDisplayingCell_0_0"),
        ),
        (
            IOS_PREDICATE_BY,
            'type IN {"XCUIElementTypeCell", "XCUIElementTypeButton", "XCUIElementTypeStaticText"} AND '
            '(label CONTAINS[c] "New device" OR label CONTAINS[c] "Works with Google" '
            'OR label CONTAINS[c] "Matter-enabled device" OR name CONTAINS "preferenceDisplayingCell_")',
        ),
        (AppiumBy.ACCESSIBILITY_ID, "BottomSheetPresentationViewController"),
    )
    ADD_DEVICE_LOADING_LOCATORS: Tuple[Locator, ...] = (
        (
            IOS_PREDICATE_BY,
            'type == "XCUIElementTypeStaticText" AND ('
            'label CONTAINS[c] "Looking for" OR value CONTAINS[c] "Looking for" '
            'OR label CONTAINS[c] "Searching" OR value CONTAINS[c] "Searching" '
            'OR label CONTAINS[c] "Scanning" OR value CONTAINS[c] "Scanning" '
            'OR label CONTAINS[c] "Loading" OR value CONTAINS[c] "Loading" '
            'OR label CONTAINS[c] "Getting ready" OR value CONTAINS[c] "Getting ready")',
        ),
        (
            IOS_PREDICATE_BY,
            'type == "XCUIElementTypeActivityIndicator" AND visible == 1',
        ),
    )
    ADD_DEVICE_CLOSE_BTN_LOCATORS: Tuple[Locator, ...] = (
        (AppiumBy.IOS_CLASS_CHAIN, '**/XCUIElementTypeButton[`name == "closeButton"`]'),
        (
            IOS_PREDICATE_BY,
            'type == "XCUIElementTypeButton" AND '
            '(name IN {"closeButton", "close", "Close", "bottomSheetTopHandleViewContainer"} '
            'OR label IN {"Close", "close", "Close popup"})',
        ),
        (AppiumBy.ACCESSIBILITY_ID, "closeButton"),
        (AppiumBy.ACCESSIBILITY_ID, "Close"),
        (AppiumBy.ACCESSIBILITY_ID, "bottomSheetTopHandleViewContainer"),
        (
            IOS_PREDICATE_BY,
            'type == "XCUIElementTypeButton" AND (name IN {"Back", "back"} OR label == "Back")',
        ),
    )

    HOME_READY_LOCATORS: Tuple[Locator, ...] = (
        (
            AppiumBy.ACCESSIBILITY_ID,
            getattr(constants, "GHA_ADD_DEVICES_BTN_ACCESSIBILITY_ID", "AddToHomeButton"),
        ),
        (AppiumBy.ACCESSIBILITY_ID, "AddToHomeButton"),
        (AppiumBy.ACCESSIBILITY_ID, "Add"),
        (AppiumBy.ACCESSIBILITY_ID, "homeViewTabBarAccessibilityID"),
        (AppiumBy.IOS_CLASS_CHAIN, "**/XCUIElementTypeTabBar"),
    )

    def __init__(self, driver: WebDriver) -> None:
        """Initialize GHASession with Appium driver and instantiate all iGHA page objects.
        Args:
            driver (WebDriver): The active Appium WebDriver instance.
        """
        self.driver = driver
        self.timeout = getattr(constants, "DEFAULT_TIMEOUT_SECONDS", 15.0)
        self._logger = logging_utils.get_logger(__name__, "gha_session")
        self._gha_stopped_in_cleanup = False
        self._device_removed_in_emergency = False
        self._last_device_selection_state: str = ""
        self._last_device_selection_detail: str = ""
        page_classes = [
            GHAHomePage,
            GHAAccountPicker,
            GHADevicePage,
            GHASetUpDevicePage,
            GHAAddPage,
            GHAAddDevicePage,
            GHAEnterPairingCodePage,
            GHAPrivacyGuidelinesPage,
            GHAHelpImproveCameraDevicePage,
            GHAWatchSetupVideoPage,
            GHAConnectDeviceToGoogleAccountPage,
            GHACommissioningPageObject,
            GHAWhereIsThisDevicePage,
            GHACameraActivatedPage,
            GHAYouShouldNowSeeLiveVideoPage,
            GHAChooseWhetherYouWantToTurnOnVideoPage,
            GHAAdjustYourMicSettingsPage,
            GHAFamiliarFaceDetectionPage,
            GHAPartnerNotificationsPage,
            GHAStayInTheKnowPage,
            GHAYourCameraDeviceIsReadyPage,
            GHASettingsPage,
            GHATabPage,
            GHADeviceSettingPage,
            GHACameraLivePage,
            GHASingleDeviceFoundPage,
        ]
        for cls in page_classes:
            attr_name = cls.__name__.lower()
            page_instance = cls(driver)
            page_instance.session = self
            setattr(self, attr_name, page_instance)

    @classmethod
    def _resolve_session(cls, ctx: Any) -> "GHASession":
        """Resolve GHASession whether `ctx` is already GHASession or a delegating BaseTestCase."""
        if isinstance(ctx, cls):
            return ctx
        existing = getattr(ctx, "session", None)
        if isinstance(existing, cls):
            return existing
        return ctx

    def __getattr__(self, name: str) -> Any:
        """Automatically delegate method lookup across all registered pages."""
        if name.startswith("__") and name.endswith("__"):
            raise AttributeError(name)
        for page in self.__dict__.values():
            if hasattr(page, name):
                return getattr(page, name)
        raise AttributeError(f"'{self.__class__.__name__}' object has no attribute '{name}'")

    @contextmanager
    def _no_implicit_wait(self) -> Iterator[None]:
        """Temporarily set Appium implicit wait to 0s for fast non-blocking UI probes."""
        default_wait = getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0)
        try:
            if hasattr(self.driver, "implicitly_wait"):
                self.driver.implicitly_wait(0)
        except Exception:
            pass
        try:
            yield
        finally:
            try:
                if hasattr(self.driver, "implicitly_wait"):
                    self.driver.implicitly_wait(default_wait)
            except Exception:
                pass

    def _find_matching_element(
            self, locators: Tuple[Locator, ...], allow_hidden: bool = False
    ) -> Optional[Any]:
        """Return the first matching element across locators with 0s implicit wait, or None."""
        if not hasattr(self.driver, "find_elements"):
            return None
        with self._no_implicit_wait():
            for by, loc in locators:
                try:
                    elems = self.driver.find_elements(by, loc)
                    first_elem: Optional[Any] = None
                    for elem in elems:
                        if first_elem is None:
                            first_elem = elem
                        try:
                            if elem.is_displayed():
                                return elem
                        except (StaleElementReferenceException, WebDriverException):
                            continue
                    if allow_hidden and first_elem is not None:
                        return first_elem
                except Exception:
                    continue
        return None

    def _count_nearby_device_cards(self) -> int:
        """Count visible device cards or VID:PID:discriminator labels on screen (0s implicit wait)."""
        if not hasattr(self.driver, "find_elements"):
            return 0
        with self._no_implicit_wait():
            id_count = 0
            btn_count = 0
            try:
                id_count = len(self.driver.find_elements(*self.DEVICE_ID_TEXT_LOCATOR))
            except Exception:
                pass
            try:
                btn_count = len(
                    self.driver.find_elements(
                        IOS_PREDICATE_BY,
                        'type == "XCUIElementTypeButton" AND name == "image-title-subtitle" AND visible == 1',
                    )
                )
            except Exception:
                pass
            return max(id_count, btn_count)

    def _is_setup_nearby_devices_page_present(self) -> bool:
        """Return True if the multi-device 'Set up nearby devices' page is currently on screen."""
        if self._count_nearby_device_cards() >= 2:
            return True
        return self._find_matching_element(self.NEARBY_DEVICES_PAGE_LOCATORS,
                                           allow_hidden=True) is not None

    def _is_single_device_page_present(self) -> bool:
        """Return True if the 'Single Device Found' page is currently on screen."""
        card_count = self._count_nearby_device_cards()
        if card_count >= 2:
            return False
        if (
                self._find_matching_element(
                    (self.SINGLE_DEVICE_NAV_BAR_LOCATOR, self.SINGLE_DEVICE_SUBTITLE_LOCATOR),
                    allow_hidden=True,
                )
                is not None
        ):
            return True
        has_next = self._find_matching_element(self.SINGLE_DEVICE_NEXT_BTN_LOCATORS,
                                               allow_hidden=True) is not None
        has_diff = self._find_matching_element(self.DIFFERENT_DEVICE_BTN_LOCATORS,
                                               allow_hidden=True) is not None
        return has_next and has_diff and card_count <= 1

    def _is_add_a_device_page_present(self) -> bool:
        """Return True if GHA is still on the 'Add a device' / loading page (neither result screen appeared)."""
        if self._is_single_device_page_present() or self._is_setup_nearby_devices_page_present():
            return False
        if self._find_matching_element(self.ADD_A_DEVICE_PAGE_LOCATORS,
                                       allow_hidden=True) is not None:
            return True
        if self._find_matching_element(self.ADD_DEVICE_LOADING_LOCATORS,
                                       allow_hidden=False) is not None:
            return True
        return self._find_matching_element(self.ADD_DEVICE_CLOSE_BTN_LOCATORS,
                                           allow_hidden=True) is not None

    def _wait_for_discovery_result_page(self, timeout: Optional[float] = None) -> str:
        """Poll after entering 'Add a device' until 'Single Device Found' or 'Set up nearby devices' appears.
        Returns:
            'single'           -> Single Device Found screen appeared.
            'nearby_list'      -> Multi-device 'Set up nearby devices' screen appeared.
            'add_device_stuck' -> Timed out while still on the 'Add a device' screen.
            'unknown'          -> Driver is a non-DOM stub or neither marker was detected.
        """
        if not hasattr(self.driver, "find_elements"):
            return "unknown"
        wait_timeout = (
            float(timeout)
            if timeout is not None
            else float(getattr(constants, "ADD_DEVICE_PAGE_TIMEOUT_SECONDS",
                               self.ADD_DEVICE_PAGE_TIMEOUT_SECONDS))
        )
        poll_interval = float(
            getattr(constants, "ADD_DEVICE_POLL_INTERVAL_SECONDS",
                    self.ADD_DEVICE_POLL_INTERVAL_SECONDS)
        )
        deadline = time.time() + max(0.1, wait_timeout)
        saw_add_device_page = False
        while True:
            if self._is_setup_nearby_devices_page_present():
                self._logger.info(
                    "[Device Selection] Detected multi-device 'Set up nearby devices' page.")
                return "nearby_list"
            if self._is_single_device_page_present():
                self._logger.info("[Device Selection] Detected 'Single Device Found' page.")
                return "single"
            if self._is_add_a_device_page_present():
                saw_add_device_page = True
            elif not saw_add_device_page:
                # If no 'Add a device', 'Single', or 'Set up nearby devices' elements exist at all
                # (e.g. a unit-test mock driver returning [] for all find_elements calls), do not block.
                if self._find_matching_element(self.HOME_READY_LOCATORS, allow_hidden=True) is None:
                    return "unknown"
            if time.time() >= deadline:
                break
            time.sleep(poll_interval)
        if saw_add_device_page or self._is_add_a_device_page_present():
            return "add_device_stuck"
        return "unknown"

    def _close_add_device_page(self) -> bool:
        """Click the 'Close' button on the 'Add a device' page to return to the GHA Home/Devices screen."""
        self._logger.info("[Device Selection] Clicking 'Close' on 'Add a device' page...")
        clicked_any = False
        for step in range(1, 3):
            btn = self._find_matching_element(self.ADD_DEVICE_CLOSE_BTN_LOCATORS, allow_hidden=True)
            if btn is None:
                break
            try:
                if step == 1:
                    btn.click()
                else:
                    rect = btn.rect
                    self.driver.execute_script(
                        "mobile: tap",
                        {
                            "x": int(rect["x"] + rect["width"] / 2),
                            "y": int(rect["y"] + rect["height"] / 2),
                        },
                    )
                clicked_any = True
            except Exception as click_err:
                self._logger.debug(
                    f"[Device Selection] Close button click fallback ({click_err}); trying tap...")
                try:
                    rect = btn.rect
                    self.driver.execute_script(
                        "mobile: tap",
                        {
                            "x": int(rect["x"] + rect["width"] / 2),
                            "y": int(rect["y"] + rect["height"] / 2),
                        },
                    )
                    clicked_any = True
                except Exception:
                    pass
            time.sleep(1.5)
            if (
                    self._find_matching_element(self.ADD_DEVICE_CLOSE_BTN_LOCATORS) is None
                    and self._find_matching_element(self.HOME_READY_LOCATORS) is not None
            ):
                self._logger.info(
                    "[Device Selection] Closed 'Add a device' page and returned to Home screen.")
                return True
        if not clicked_any and hasattr(self.driver, "execute_script"):
            self._logger.warning(
                "[Device Selection] Close button not found via locators; tapping top-left corner (28, 56)..."
            )
            try:
                self.driver.execute_script("mobile: tap", {"x": 28, "y": 56})
                time.sleep(1.5)
                return True
            except Exception as tap_err:
                self._logger.error(
                    f"[Device Selection] Failed to close 'Add a device' page: {tap_err}")
                return False
        return clicked_any

    def _record_device_selection_failure(self, state: str, detail: str = "") -> None:
        """Record the specific state inside device selection on both GHASession and delegating wrapper."""
        self._last_device_selection_state = state
        self._last_device_selection_detail = detail
        sess = GHASession._resolve_session(self)
        if sess is not self:
            sess._last_device_selection_state = state
            sess._last_device_selection_detail = detail

    def _open_add_device_page(self, re_enter: bool, swallow_errors: bool) -> bool:
        """Navigate into the 'Add a device' page, clicking '+' first when re-entering from Home."""
        step_stage = "OPEN_SETUP_DEVICE_PAGE"
        try:
            need_click_plus = re_enter
            if not need_click_plus and hasattr(self.driver, "find_elements"):
                add_cell_id = getattr(
                    constants, "GHA_ADD_PAGE_DEVICE_BTN_ACCESSIBILITY_ID",
                    "preferenceDisplayingCell_0_0"
                )
                add_sheet_open = (
                        self._find_matching_element(
                            (
                                (AppiumBy.ACCESSIBILITY_ID, add_cell_id),
                                (AppiumBy.ACCESSIBILITY_ID,
                                 "BottomSheetPresentationViewController"),
                            ),
                            allow_hidden=True,
                        )
                        is not None
                )
                plus_btn_visible = (
                        self._find_matching_element(
                            (
                                (
                                    AppiumBy.ACCESSIBILITY_ID,
                                    getattr(constants, "GHA_ADD_DEVICES_BTN_ACCESSIBILITY_ID",
                                            "AddToHomeButton"),
                                ),
                                (AppiumBy.ACCESSIBILITY_ID, "AddToHomeButton"),
                            )
                        )
                        is not None
                )
                if plus_btn_visible and not add_sheet_open:
                    need_click_plus = True
            if need_click_plus:
                step_stage = "CLICK_ADD_PLUS_BUTTON"
                self._logger.info(
                    "[Device Selection] Clicking '+' (Add devices) button to open 'Add a device'...")
                plus_res = GHAHomePage.click_add_devices_button(self)
                if plus_res is False:
                    detail = "Failed clicking '+' (Add devices) button."
                    self._record_device_selection_failure(step_stage, detail)
                    self._logger.error(f"[Device Selection][{step_stage}] {detail}")
                    return False
            step_stage = "OPEN_SETUP_DEVICE_PAGE"
            nav_result = GHAAddPage.navigate_to_setup_device_page(self)
            if nav_result is False:
                detail = "Failed to open 'Set up device' / 'Add a device' page."
                self._record_device_selection_failure(step_stage, detail)
                self._logger.error(f"[Device Selection][{step_stage}] {detail}")
                return False
            return True
        except Exception as nav_err:
            self._record_device_selection_failure(step_stage, str(nav_err))
            if not swallow_errors:
                try:
                    setattr(
                        nav_err,
                        "failure_stage",
                        f"HANDLE_DEVICE_SELECTION_STEPS:{step_stage}",
                    )
                except Exception:
                    pass
                raise
            self._logger.error(
                f"[Device Selection][{step_stage}] Navigation to 'Set up device' failed: {nav_err}")
            return False

    @classmethod
    def _is_wda_connection_error(cls, exc: Exception) -> bool:
        """Return True if the exception indicates WDA (127.0.0.1:8100) or the Appium session disconnected."""
        msg = str(exc)
        return any(sig in msg for sig in cls.WDA_ERROR_SIGNATURES)

    def _reconnect_wda_driver(self) -> bool:
        """Rebuild the Appium WebDriver session in-place when WDA (127.0.0.1:8100) disconnects."""
        self._logger.warning(
            "[WDA Reconnect] Detected dead WDA connection (127.0.0.1:8100). Rebuilding Appium WebDriver session..."
        )
        device_tech_info = getattr(self.driver, "device_tech_info", None)
        try:
            self.driver.quit()
        except Exception:
            pass
        try:
            options = AppiumOptions()
            options.load_capabilities(constants.IOS_CAPABILITIES)
            lock_ctx = contextmanager(lambda: (yield))()
            try:
                import fcntl as _fcntl
                import os as _os
                import tempfile as _tempfile

                @contextmanager
                def _wda_lock():
                    lf = open(_os.path.join(_tempfile.gettempdir(), "ios_automation_wda_init.lock"),
                              "a+")
                    try:
                        _fcntl.flock(lf.fileno(), _fcntl.LOCK_EX)
                        yield
                    finally:
                        try:
                            _fcntl.flock(lf.fileno(), _fcntl.LOCK_UN)
                        except OSError:
                            pass
                        lf.close()

                lock_ctx = _wda_lock()
            except Exception:
                pass
            with lock_ctx:
                new_driver = webdriver.Remote(constants.APPIUM_SERVER_URL, options=options)
            new_driver.implicitly_wait(getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0))
            if device_tech_info is not None:
                new_driver.device_tech_info = device_tech_info
            self.driver.__dict__.update(new_driver.__dict__)
            self._logger.info(
                f"[WDA Reconnect] Successfully re-established Appium/WDA session (session_id={self.driver.session_id})."
            )
            return True
        except Exception as reconnect_err:
            self._logger.error(
                f"[WDA Reconnect] Failed to rebuild Appium WebDriver session: {reconnect_err}")
            return False

    def _get_device_grid_view(self):
        """Locate the device grid collection view or fallback scrollable container (0s implicit wait)."""
        default_wait = getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0)
        try:
            self.driver.implicitly_wait(0)
            for by, loc in self.GRID_VIEW_LOCATORS:
                try:
                    for elem in self.driver.find_elements(by, loc):
                        if elem.is_displayed():
                            return elem
                except Exception:
                    continue
        finally:
            try:
                self.driver.implicitly_wait(default_wait)
            except Exception:
                pass
        return None

    def _pull_down_to_refresh(self, element=None) -> None:
        """Perform a downward drag gesture on the element (or screen viewport) to trigger iOS pull-to-refresh."""
        rect: Optional[Dict[str, int]] = None
        if element is not None:
            try:
                rect = element.rect
            except Exception:
                rect = None
        if not rect:
            try:
                win = self.driver.get_window_size()
                rect = {
                    "x": 0,
                    "y": 100,
                    "width": int(win.get("width", 390)),
                    "height": max(300, int(win.get("height", 844)) - 180),
                }
            except Exception:
                rect = {"x": 0, "y": 100, "width": 390, "height": 600}
        center_x = rect["x"] + rect["width"] // 2
        start_y = rect["y"] + int(rect["height"] * 0.15)
        end_y = rect["y"] + int(rect["height"] * 0.65)
        actions = ActionChains(self.driver)
        actions.w3c_actions = ActionBuilder(
            self.driver, mouse=PointerInput(interaction.POINTER_TOUCH, "touch")
        )
        actions.w3c_actions.pointer_action.move_to_location(center_x, start_y)
        actions.w3c_actions.pointer_action.pointer_down()
        actions.w3c_actions.pointer_action.pause(0.3)
        actions.w3c_actions.pointer_action.move_to_location(center_x, end_y)
        actions.w3c_actions.pointer_action.pause(0.5)
        actions.w3c_actions.pointer_action.pointer_up()
        actions.perform()

    def _dismiss_setup_new_devices_sheet(self, timeout: float = 10.0) -> bool:
        """Check for and dismiss the 'Set up new devices?' bottom sheet if it appears after launch.
        Args:
            timeout (float): Max time in seconds to poll for the bottom sheet (defaults to 5.0s).
        Returns:
            bool: True if the sheet was detected and dismissed, False otherwise.
        """
        self._logger.info(
            f"Checking for 'Set up new devices?' bottom sheet (polling up to {timeout}s)...")
        start_time = time.time()
        not_now_locators = [
            (AppiumBy.XPATH,
             '//XCUIElementTypeButton[@name="actionBarSecondaryButton" or @name="Not now" or @label="Not now"]'),
            (AppiumBy.XPATH, '//XCUIElementTypeStaticText[@name="Not now" or @label="Not now"]'),
            (AppiumBy.ACCESSIBILITY_ID, "actionBarSecondaryButton"),
            (AppiumBy.ACCESSIBILITY_ID, "Not now")
        ]
        while time.time() - start_time < timeout:
            try:
                self.driver.implicitly_wait(0)
                for by, loc in not_now_locators:
                    btns = self.driver.find_elements(by, loc)
                    for btn in btns:
                        try:
                            if btn.is_displayed():
                                self._logger.info(
                                    "Detected 'Set up new devices?' prompt. Clicking 'Not now'...")
                                btn.click()
                                time.sleep(1.0)
                                return True
                        except (StaleElementReferenceException, WebDriverException):
                            continue
            except Exception:
                pass
            finally:
                self.driver.implicitly_wait(
                    getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0))
            time.sleep(0.5)
        self._logger.info("No 'Set up new devices?' bottom sheet detected. Continuing.")
        return False

    def _get_cleanup_candidate_names(self, device_name: Optional[str] = None) -> List[str]:
        """Collect distinct device/tile names (target, resolved alias, hardware fallback) for GHA cleanup."""
        sess = GHASession._resolve_session(self)
        raw_candidates: List[Any] = [
            device_name,
            getattr(self, "device_name", None),
            getattr(sess, "device_name", None),
            getattr(sess, "_resolved_device_name", None),
            getattr(getattr(sess, "ghacommissioningpageobject", None), "_cm_resolved_tile_name",
                    None),
            getattr(getattr(sess, "ghasettingspage", None), "_resolved_device_name", None),
        ]
        primary = next((str(c).strip() for c in raw_candidates if isinstance(c, str) and c.strip()),
                       "")
        low = primary.lower()
        if "doorbell" in low and low != "doorbell":
            raw_candidates.append("Doorbell")
        if "camera" in low and low != "camera":
            raw_candidates.append("Camera")

        seen = set()
        out: List[str] = []
        for item in raw_candidates:
            if not isinstance(item, str):
                continue
            cleaned = " ".join(item.split()).strip()
            if not cleaned or cleaned.lower() in seen:
                continue
            seen.add(cleaned.lower())
            out.append(cleaned)
        return out

    def cleanup_leftover_device_if_present(self, device_name: Optional[str] = None) -> bool:
        """Best-effort pre/post-test check: if a leftover target device tile exists in GHA, remove it cleanly."""
        sess = GHASession._resolve_session(self)
        candidates = sess._get_cleanup_candidate_names(device_name)
        if not candidates or sess.driver is None:
            return False
        try:
            if not sess._is_gha_running():
                if not sess.start_gha():
                    return False
                time.sleep(2.0)
            sess.refresh_gha_devices()
            dev_page = getattr(sess, "ghadevicepage", None) or GHADevicePage(sess.driver)
            matched: Optional[str] = None
            primary = candidates[0]
            for cand in candidates:
                is_fb = cand.lower() != primary.lower()
                if hasattr(dev_page,
                           "_is_target_device_visible_on_screen") and dev_page._is_target_device_visible_on_screen(
                        cand, exact_tile_match=is_fb
                ):
                    matched = cand
                    break
            if not matched and hasattr(dev_page, "_scroll_down_and_find"):
                try:
                    found_name = dev_page._scroll_down_and_find(primary, max_scrolls=3)
                    if found_name:
                        matched = found_name if isinstance(found_name, str) else primary
                except Exception:
                    pass
            if not matched:
                return False
            sess._logger.warning(
                f"[Leftover Cleanup] Found leftover device '{matched}' in GHA; removing before continuing..."
            )
            sess._resolved_device_name = matched
            return sess._emergency_recover_and_remove_device(attempts=1)
        except Exception as err:
            sess._logger.warning(
                f"[Leftover Cleanup] Failed cleaning up leftover GHA device: {err}")
            return False

    def _emergency_recover_and_remove_device(self,
                                             attempts: int = EMERGENCY_REMOVE_ATTEMPTS) -> bool:
        """Restart GHA and remove the (already commissioned) device so the next run starts clean.
        Note: Hardware reset (smart plug on/off + ADB factory reset) is only run during 'post-test cleanup'.
        Returns:
            True if handle_remove_device() completed without raising.
        """
        sess = GHASession._resolve_session(self)
        candidates = sess._get_cleanup_candidate_names()
        primary_name = candidates[0] if candidates else getattr(sess, "device_name", None)
        if len(candidates) > 1 and not getattr(sess, "_resolved_device_name", None):
            sess._resolved_device_name = candidates[1]
        if getattr(sess, "ghasettingspage", None) is not None and getattr(sess,
                                                                          "_resolved_device_name",
                                                                          None):
            sess.ghasettingspage._resolved_device_name = sess._resolved_device_name

        removed = False
        for attempt in range(1, attempts + 1):
            sess._logger.warning(
                f"[Emergency Teardown] Attempt {attempt}/{attempts}: restarting GHA to reset navigation state..."
            )
            try:
                sess.stop_gha()
                time.sleep(2.0)
                sess.start_gha()
                time.sleep(5.0)
                sess._logger.info("[Emergency Teardown] Navigating to Settings to remove device...")
                if GHATabPage.enter_home_settings_page(sess) is False:
                    raise RuntimeError(
                        "Failed to enter Home settings page during emergency teardown.")
                opened = False
                for cand in (candidates or [primary_name]):
                    if GHASettingsPage.open_device_settings(sess, device_name=cand) is not False:
                        opened = True
                        break
                if not opened:
                    raise RuntimeError(
                        f"Failed to open device settings for {candidates or [primary_name]} in Home settings; "
                        "skipping handle_remove_device() to avoid scrolling Home Settings."
                    )
                sess.handle_remove_device()
                removed = True
                sess._device_removed_in_emergency = True
                sess._logger.info(
                    "[Emergency Teardown] Device successfully removed during emergency cleanup.")
                break
            except Exception as cleanup_err:
                sess._logger.error(
                    f"[Emergency Teardown] Attempt {attempt}/{attempts} failed: {cleanup_err}")
        try:
            sess.refresh_gha_devices()
        except Exception as refresh_err:
            sess._logger.warning(f"[Emergency Teardown] Refresh GHA devices failed: {refresh_err}")
        return removed

    def _start_wda_keepalive(self, interval_seconds: float = 15.0) -> threading.Event:
        """Send a lightweight query_app_state command every interval_seconds to prevent Appium's 60s newCommandTimeout."""
        stop_event = threading.Event()

        def _heartbeat() -> None:
            while not stop_event.wait(interval_seconds):
                try:
                    self.driver.query_app_state(constants.GHA_BUNDLE_ID)
                except Exception as hb_err:
                    self._logger.debug(f"[WDA KeepAlive] Heartbeat ignored error: {hb_err}")

        thread = threading.Thread(target=_heartbeat, name="wda-keepalive", daemon=True)
        thread.start()
        return stop_event

    def reset_target_device(self, reason: str = "post-test cleanup") -> bool:
        """Reset devices at post-test cleanup.

        When `CambrionixUtils.is_cambrionix_reset_enabled()` is True (default), stops GHA
        and cuts power to the target device's Cambrionix port(s) instead of running
        Smart Plug power-cycle + ADB factory reset.
        """
        device = str(getattr(self, "device_name", "") or "ALL")
        sess = GHASession._resolve_session(self)
        sess._device_reset_done_in_run = True
        if CambrionixUtils.is_cambrionix_reset_enabled():
            self._logger.info(
                f"[Device Reset] '{device}' -> Cambrionix power_off ({reason or 'n/a'})"
            )
            try:
                if self.stop_gha():
                    self._gha_stopped_in_cleanup = True
            except Exception:
                pass
            power_ok = CambrionixUtils.power_off_device(
                device,
                reason=reason or "post-test cleanup",
                notify_log_hooks=True,
            )
            CambrionixUtils.mark_iteration_powered_off(getattr(self, "iteration", None))
            self._logger.info(
                f"[Device Reset] Result for '{device}' ({reason or 'n/a'}): "
                f"cambrionix_power_off={'SUCCESS' if power_ok else 'FAILED'}."
            )
            return power_ok

        self._logger.info(
            f"[Device Reset] '{device}' -> Smart plug power-cycle + ADB factory reset ({reason or 'n/a'})"
        )
        plug_ok = False
        try:
            self._logger.info(
                "[Device Reset] Step 1/2: Running Smart plug power-cycle (plug on/off)...")
            GHACommissioningPageObject.power_cycle_smart_plug(self)
            plug_ok = True
            self._logger.info("[Device Reset] Step 1/2: Smart plug power-cycle SUCCESS.")
        except Exception as plug_err:
            self._logger.error(
                f"[Device Reset] Step 1/2: Smart plug power-cycle FAILED: {plug_err}")
        try:
            if self.stop_gha():
                self._gha_stopped_in_cleanup = True
        except Exception:
            pass
        self._logger.info(
            "[Device Reset] Step 2/2: Running ADB factory reset (with WDA keep-alive)...")
        stop_keepalive = self._start_wda_keepalive(interval_seconds=15.0)
        try:
            adb_target = device if DeviceResetUtils.get_config(
                device) is not None else "Ref2 Battery Camera"
            adb_ok = DeviceResetUtils.adb_factory_reset(adb_target, reason=reason)
        finally:
            stop_keepalive.set()
        self._logger.info(
            f"[Device Reset] Step 2/2: ADB factory reset {'SUCCESS' if adb_ok else 'FAILED'}.")
        ok = plug_ok and adb_ok
        self._logger.info(
            f"[Device Reset] Result for '{device}' ({reason or 'n/a'}): "
            f"smart_plug={'SUCCESS' if plug_ok else 'FAILED'}, adb_reset={'SUCCESS' if adb_ok else 'FAILED'}."
        )
        return ok

    def refresh_gha_devices(self, timeout: float = 5.0) -> None:
        """Refresh all devices in the Google Home App (iOS).
        Ensures the Devices tab is active, performs a pull-to-refresh on the device grid
        (or screen viewport fallback), and waits for the iOS activity spinner to disappear.
        Args:
            timeout: The maximum time in seconds to wait for refresh to complete.
                     Defaults to 5 seconds.
        """
        default_wait = getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0)
        try:
            time.sleep(3)
            grid_view = self._get_device_grid_view()
            if grid_view is None:
                self._logger.info(
                    "Device grid not immediately visible; navigating to Devices tab before refresh...")
                try:
                    devices_tab = getattr(getattr(constants, "TAB", None), "DEVICES", "Devices")
                    GHATabPage(self.driver).go_to_tab(devices_tab)
                    time.sleep(1.5)
                except Exception as tab_err:
                    self._logger.debug(
                        f"GHATabPage.go_to_tab fallback ({tab_err}); trying direct Devices tab tap...")
                    try:
                        self.driver.implicitly_wait(0)
                        btns = self.driver.find_elements(
                            AppiumBy.IOS_CLASS_CHAIN,
                            '**/XCUIElementTypeTabBar/**/XCUIElementTypeButton[`name == "Devices" OR label == "Devices"`]',
                        )
                        for btn in btns:
                            if btn.is_displayed():
                                btn.click()
                                time.sleep(1.5)
                                break
                    except Exception:
                        pass
                    finally:
                        try:
                            self.driver.implicitly_wait(default_wait)
                        except Exception:
                            pass
                grid_view = self._get_device_grid_view()
            self._pull_down_to_refresh(grid_view)
            time.sleep(0.5)
            spinner_locator = (
                AppiumBy.IOS_CLASS_CHAIN,
                "**/XCUIElementTypeActivityIndicator",
            )
            try:
                self.driver.implicitly_wait(0)
                WebDriverWait(self.driver, timeout).until(
                    EC.invisibility_of_element_located(spinner_locator)
                )
            finally:
                try:
                    self.driver.implicitly_wait(default_wait)
                except Exception:
                    pass
            self._logger.info("GHA has been refreshed.")
        except TimeoutException:
            self._logger.critical(f"Refresh too long..., timeout: {timeout}")
        except Exception as e:
            self._logger.error(f"Failed to refresh GHA devices: {e}")

    def _is_gha_running(self) -> bool:
        """Check if GHA is currently running in the active foreground."""
        try:
            return self.driver.query_app_state(
                constants.GHA_BUNDLE_ID) == constants.APP_STATE_FOREGROUND
        except WebDriverException as e:
            self._logger.error(f"Failed to query GHA app state: {e}")
            return False

    def stop_gha(self) -> bool:
        """Terminate the GHA application, with automatic WDA fallback and self-healing."""
        try:
            app_state = self.driver.query_app_state(constants.GHA_BUNDLE_ID)
            if app_state != constants.APP_STATE_NOT_RUNNING:
                self.driver.terminate_app(constants.GHA_BUNDLE_ID)
                self._logger.info("GHA stopped successfully.")
            else:
                self._logger.info("GHA is not running.")
            self._gha_stopped_in_cleanup = False
            return True
        except WebDriverException as e:
            if getattr(self, "_gha_stopped_in_cleanup", False):
                self._gha_stopped_in_cleanup = False
                self._logger.warning(
                    f"[WDA] WDA connection dropped during post-test ADB reset ({e}), "
                    "but GHA was already stopped prior to Step 2/2. Treating stop_gha() as SUCCESS "
                    "so ScreenRecorder can finish saving the current video."
                )
                return True
            if self._is_wda_connection_error(e):
                self._logger.warning(
                    f"Failed to stop GHA due to WDA disconnect ({e}). Attempting WDA reconnect...")
                if self._reconnect_wda_driver():
                    try:
                        app_state = self.driver.query_app_state(constants.GHA_BUNDLE_ID)
                        if app_state != constants.APP_STATE_NOT_RUNNING:
                            self.driver.terminate_app(constants.GHA_BUNDLE_ID)
                            self._logger.info("GHA stopped successfully after WDA reconnect.")
                        else:
                            self._logger.info("GHA is not running (verified after WDA reconnect).")
                        return True
                    except WebDriverException as retry_err:
                        self._logger.error(f"Failed to stop GHA after WDA reconnect: {retry_err}")
                        return False
            self._logger.error(f"Failed to stop GHA: {e}")
            return False

    def ensure_device_unlocked(self) -> bool:
        """Check if iOS screen is locked before a test run or GHA launch, and auto-unlock if needed."""
        try:
            if hasattr(self.driver, "is_locked") and self.driver.is_locked():
                return BasePage._unlock_device_if_locked(self)
            return True
        except WebDriverException as e:
            if self._is_wda_connection_error(e) and self._reconnect_wda_driver():
                return BasePage._unlock_device_if_locked(self)
            self._logger.warning(f"Failed to check lock state: {e}")
            return False
        except Exception as e:
            self._logger.warning(f"Unexpected error checking lock state: {e}")
            return False

    def start_gha(self, timeout: float = 10.0) -> bool:
        """Start GHA and ensure it is running in the active foreground."""
        self._gha_stopped_in_cleanup = False
        self.ensure_device_unlocked()
        if self._is_gha_running():
            self._logger.info("GHA is already running in foreground.")
            return True
        self._logger.info("Starting Google Home App on iOS...")
        try:
            self.driver.activate_app(constants.GHA_BUNDLE_ID)
            self._dismiss_setup_new_devices_sheet()
        except WebDriverException as e:
            if self._is_wda_connection_error(e) and self._reconnect_wda_driver():
                try:
                    self.driver.activate_app(constants.GHA_BUNDLE_ID)
                    self._dismiss_setup_new_devices_sheet()
                except WebDriverException as retry_err:
                    self._logger.error(f"Failed to activate GHA after WDA reconnect: {retry_err}")
                    return False
            else:
                self._logger.error(f"Failed to activate GHA: {e}")
                return False
        start_time = time.time()
        while time.time() - start_time < timeout:
            if self._is_gha_running():
                self._logger.info("GHA launched successfully in foreground.")
                return True
            try:
                self.driver.activate_app(constants.GHA_BUNDLE_ID)
            except WebDriverException:
                pass
        self._logger.error(f"Timed out after {timeout}s waiting for GHA.")
        return False

    def _restart_gha_to_home(self) -> None:
        """Terminate and relaunch GHA so navigation starts from the home screen."""
        self.stop_gha()
        time.sleep(2.0)
        if not self.start_gha():
            self._logger.warning("[Device Selection] GHA did not come to foreground after restart.")
        time.sleep(3.0)

    def _try_select_target_device_once(self, target_name: str, swallow_errors: bool) -> bool:
        """One pass: open 'Add a device' and select the target (single-device screen or nearby list).
        If GHA stays on the 'Add a device' page too long without either the Single Device page
        or the multi-device 'Set up nearby devices' page appearing, clicks Close and re-enters
        the 'Add a device' page before searching.
        Args:
            target_name: Device name to select.
            swallow_errors: If True, navigation errors are logged and treated as 'not found'
                (so the caller can retry). If False, they propagate with their original traceback.
        """
        self._last_device_selection_state = ""
        self._last_device_selection_detail = ""
        max_reentries = max(
            0, int(getattr(constants, "ADD_DEVICE_MAX_REENTRIES", self.ADD_DEVICE_MAX_REENTRIES))
        )
        wait_timeout = float(
            getattr(constants, "ADD_DEVICE_PAGE_TIMEOUT_SECONDS",
                    self.ADD_DEVICE_PAGE_TIMEOUT_SECONDS)
        )
        total_entries = max_reentries + 1
        for entry_idx in range(1, total_entries + 1):
            is_reentry = entry_idx > 1
            if not self._open_add_device_page(re_enter=is_reentry, swallow_errors=swallow_errors):
                return False
            page_state = self._wait_for_discovery_result_page(timeout=wait_timeout)
            if page_state == "add_device_stuck":
                if entry_idx < total_entries:
                    self._logger.warning(
                        f"[Device Selection] Stayed on 'Add a device' page for {wait_timeout:.1f}s "
                        "without 'Single Device' or 'Set up nearby devices' appearing. "
                        f"Clicking Close and re-entering 'Add a device' page (retry {entry_idx}/{max_reentries})..."
                    )
                    self._close_add_device_page()
                    continue
                detail = (
                    f"Still stuck on 'Add a device' loading page after {total_entries} entries "
                    "(neither 'Single Device' nor 'Set up nearby devices' appeared)."
                )
                self._record_device_selection_failure("ADD_A_DEVICE_STUCK", detail)
                self._logger.error(f"[Device Selection][ADD_A_DEVICE_STUCK] {detail}")
                self._close_add_device_page()
                return False
            single_err = ""
            if page_state != "nearby_list":
                self._logger.info("Checking for Single Device Found screen before checking list...")
                try:
                    if GHASingleDeviceFoundPage.handle_if_present(self,
                                                                  target_device_name=target_name,
                                                                  timeout=3.0):
                        self._logger.info(
                            f"Target device '{target_name}' successfully confirmed and selected via Single Device screen!"
                        )
                        time.sleep(2.0)
                        return True
                except Exception as e:
                    single_err = str(e)
                    self._logger.warning(f"Error checking Single Device screen: {e}")
                # If SingleDeviceFoundPage detected a non-target device, it clicked Close/Back and
                # re-entered 'Add a device'. Ensure that re-entered page also transitions out of 'Add a device'.
                if page_state == "single":
                    post_state = self._wait_for_discovery_result_page(timeout=wait_timeout)
                    if post_state == "add_device_stuck":
                        if entry_idx < total_entries:
                            self._logger.warning(
                                "[Device Selection] Stuck on 'Add a device' page after Single Device mismatch recovery. "
                                f"Clicking Close and re-entering 'Add a device' page (retry {entry_idx}/{max_reentries})..."
                            )
                            self._close_add_device_page()
                            continue
                        detail = "Still stuck on 'Add a device' page after Single Device mismatch recovery."
                        self._record_device_selection_failure("SINGLE_DEVICE_MISMATCH_STUCK",
                                                              detail)
                        self._logger.error(
                            f"[Device Selection][SINGLE_DEVICE_MISMATCH_STUCK] {detail}")
                        self._close_add_device_page()
                        return False
                    page_state = post_state
            self._logger.info(
                f"Single device not present or switched to list. Searching '{target_name}' in device list..."
            )
            found = False
            try:
                found = GHASetUpDevicePage.is_device_exist_in_setup_device_page(
                    self, device_name=target_name
                )
            except Exception as list_err:
                self._record_device_selection_failure("NEARBY_LIST_SEARCH_ERROR", str(list_err))
                if not swallow_errors:
                    try:
                        setattr(
                            list_err,
                            "failure_stage",
                            "HANDLE_DEVICE_SELECTION_STEPS:NEARBY_LIST_SEARCH_ERROR",
                        )
                    except Exception:
                        pass
                    raise
                self._logger.error(
                    f"[Device Selection][NEARBY_LIST_SEARCH_ERROR] List search failed: {list_err}"
                )
                return False
            if found:
                return True
            if page_state == "nearby_list" or self._is_setup_nearby_devices_page_present():
                self._record_device_selection_failure(
                    "NEARBY_LIST_TARGET_NOT_FOUND",
                    f"Target device '{target_name}' not found in 'Set up nearby devices' list.",
                )
            elif single_err:
                self._record_device_selection_failure(
                    "SINGLE_DEVICE_HANDLE_FAILED",
                    f"Single Device screen handling failed: {single_err}",
                )
            else:
                self._record_device_selection_failure(
                    "DISCOVERY_SCREEN_NOT_DETECTED",
                    f"Neither 'Single Device Found' nor 'Set up nearby devices' appeared while looking for '{target_name}'.",
                )
            return False
        return False

    def _recover_device_discovery(self) -> None:
        """Relaunch GHA to home and refresh the device grid so discovery starts fresh.
        Note: Hardware reset (smart plug on/off + ADB factory reset) is only run during 'post-test cleanup'.
        """
        self._logger.warning(
            "[Device Selection] Recovering discovery: restarting GHA and refreshing devices...")
        self._restart_gha_to_home()
        self.refresh_gha_devices()
        self._restart_gha_to_home()

    def handle_device_selection_steps(self) -> bool:
        """Navigate to Add Device page and select target device.
        Handles both:
        1. Single device branch: Directly shows 'Next' button -> Clicks Next.
        2. Multi-device branch: Shows nearby device list -> Selects device from list.
        If the target is not discovered, restarts GHA, refreshes, and searches again
        (up to constants.DEVICE_SELECTION_MAX_ATTEMPTS total attempts).
        Raises:
            AssertionError: If the target is still not discovered after all attempts,
                with `failure_stage` set to `HANDLE_DEVICE_SELECTION_STEPS:<sub_state>`
                when a specific failure state was observed.
        """
        sess = GHASession._resolve_session(self)
        target_name = str(
            getattr(self, "device_name", None) or getattr(sess, "device_name", "") or ""
        )
        sess._last_device_selection_state = ""
        sess._last_device_selection_detail = ""
        if sess is not self:
            try:
                self._last_device_selection_state = ""
                self._last_device_selection_detail = ""
            except Exception:
                pass
        max_attempts = max(1, int(getattr(constants, "DEVICE_SELECTION_MAX_ATTEMPTS", 2)))
        for attempt in range(1, max_attempts + 1):
            is_last = attempt == max_attempts
            if attempt > 1 and hasattr(BasePage, "reset_failure_screenshot_state"):
                BasePage.reset_failure_screenshot_state(sess.driver, remove_existing=True)
            sess._logger.info(
                f"[Device Selection] Attempt {attempt}/{max_attempts} for '{target_name}'...")
            if sess._try_select_target_device_once(target_name, swallow_errors=not is_last):
                if attempt > 1:
                    sess._logger.info(
                        f"[Device Selection] '{target_name}' found after GHA restart recovery (attempt {attempt})."
                    )
                return True
            if not is_last:
                cur_state = str(
                    getattr(sess, "_last_device_selection_state", "")
                    or getattr(self, "_last_device_selection_state", "")
                    or ""
                ).strip()
                sess._logger.warning(
                    f"[Device Selection] '{target_name}' not discovered on attempt {attempt}/{max_attempts}"
                    f"{f' (state={cur_state})' if cur_state else ''}. "
                    "Restarting GHA and retrying..."
                )
                sess._recover_device_discovery()
        fail_state = (
                str(
                    getattr(sess, "_last_device_selection_state", "")
                    or getattr(self, "_last_device_selection_state", "")
                    or ""
                ).strip()
                or "UNKNOWN_SUBSTATE"
        )
        fail_detail = str(
            getattr(sess, "_last_device_selection_detail", "")
            or getattr(self, "_last_device_selection_detail", "")
            or ""
        ).strip()
        state_tag = f"[{fail_state}] "
        detail_suffix = f": {fail_detail}" if fail_detail else ""
        message = (
            f"[Device Selection] {state_tag}'{target_name}' not discovered after "
            f"{max_attempts} attempt(s){detail_suffix}"
        )
        sess._logger.error(message)
        if hasattr(BasePage, "capture_failure_screenshot"):
            BasePage.capture_failure_screenshot(sess.driver, reason=message, force=False, lock=True)
        err = AssertionError(message)
        err.failure_stage = f"HANDLE_DEVICE_SELECTION_STEPS:{fail_state}"
        raise err

    def pair_device_with_pairing_code(self) -> None:
        """Open the Enter pairing code page and submit the manual pairing code.
        Raises:
            RuntimeError: If any step of pairing code entry fails.
        """
        code = str(getattr(self, "pairing_code", "") or "")
        self._logger.info(
            f"[PairingCode] Device='{getattr(self, 'device_name', '')}' | pairing_code length={len(code)}"
        )
        if not GHAAddDevicePage.click_use_pairing_code_btn(self):
            raise RuntimeError("Failed to open 'Enter pairing code' page.")
        if not GHAEnterPairingCodePage.enter_pairing_code(self, pairing_code=code):
            raise RuntimeError("Failed to enter pairing code or proceed with 'Continue'.")

    def handle_setup_requirement_pages(self) -> None:
        """Handle privacy guidelines and product improvement consent screens."""
        GHAPrivacyGuidelinesPage.handle_privacy_guidelines_page_process(self)
        GHAHelpImproveCameraDevicePage.click_yes_i_m_in_btn(self)

    def handle_pairing_until_device_connected(self) -> bool:
        """Commission the Matter device through Apple sheets and GHA setup steps until connected.
        Once commissioning succeeds the device is already in the home, so any failure in the
        post-commissioning OOBE pages restarts GHA and removes the device before failing the test.
        """
        device_name = getattr(self, "device_name", None)
        room_name = getattr(self, "room_name", "Attic")
        GHACommissioningPageObject(self.driver).complete_commissioning_and_pairing_flow(
            device_name=device_name, room_name=room_name
        )
        if getattr(self.driver, "_commissioned_via_timeout_online", False):
            self._logger.info(
                "[Commissioning] Device was confirmed ONLINE on 'All devices' after timeout recovery; "
                "skipping post-commissioning OOBE wizard steps and continuing test flow."
            )
            try:
                setattr(self.driver, "_commissioned_via_timeout_online", False)
            except Exception:
                pass
            return True
        step = "Video history"
        try:
            GHAChooseWhetherYouWantToTurnOnVideoPage.enable_video_history_and_proceed(self)
            time.sleep(5)
            step = "Adjust your mic settings"
            GHAAdjustYourMicSettingsPage.enable_all_mic_settings_and_proceed(self)
            time.sleep(5)
            step = "Familiar face detection"
            skipped_familiar_face = (
                GHAFamiliarFaceDetectionPage.handle_familiar_face_detection_if_present(self)
            )
            step = "Notifications from partner app"
            handled_partner_notifications = (
                GHAPartnerNotificationsPage.handle_partner_notifications_if_present(self)
            )
            if handled_partner_notifications and not skipped_familiar_face:
                step = "Familiar face detection"
                skipped_familiar_face = (
                    GHAFamiliarFaceDetectionPage.handle_familiar_face_detection_if_present(
                        self, timeout=5.0
                    )
                )
            step = "Stay in the know"
            GHAStayInTheKnowPage.handle_stay_in_the_know_page_process(self)
            if not skipped_familiar_face:
                step = "Familiar face detection"
                skipped_familiar_face = (
                    GHAFamiliarFaceDetectionPage.handle_familiar_face_detection_if_present(
                        self, timeout=3.0
                    )
                )
            if not handled_partner_notifications:
                step = "Notifications from partner app"
                GHAPartnerNotificationsPage.handle_partner_notifications_if_present(
                    self, timeout=3.0
                )
            step = "Your camera device is ready"
            GHAYourCameraDeviceIsReadyPage.click_done_btn(self)
            return True
        except OOBEInternalErrorException as e:
            self._logger.error(
                f"[OOBE Failure] Internal error at '{step}' (OK already clicked): {e}")
            if hasattr(BasePage, "capture_failure_screenshot"):
                BasePage.capture_failure_screenshot(
                    self.driver, reason=f"OOBE internal error at '{step}': {e}", force=False,
                    lock=True
                )
            removed = self._emergency_recover_and_remove_device()
            raise AssertionError(
                f"Commissioning OOBE failed at '{step}' due to internal error: {e} "
                f"Emergency device removal: {'SUCCESS' if removed else 'FAILED'}."
            ) from e
        except Exception as e:
            self._logger.error(
                f"[OOBE Failure] Unexpected error at '{step}': {e}. Removing commissioned device...")
            if hasattr(BasePage, "capture_failure_screenshot"):
                BasePage.capture_failure_screenshot(
                    self.driver, reason=f"OOBE failure at '{step}': {e}", force=True, lock=True
                )
            self._emergency_recover_and_remove_device()
            raise

    def handle_verify_camera_live_stream_and_remove(self):
        """Verify camera live stream on the device page, then remove the device and run hardware reset.
        Guarantees that `reset_target_device` (Smart plug power-cycle + ADB factory reset) ALWAYS
        executes even if UI removal (`handle_remove_device`) raises an exception.
        """
        session_obj = self if isinstance(self, GHASession) else getattr(self, "session", self)
        session_obj._device_removed_in_emergency = False
        main_error: Optional[Exception] = None
        try:
            self.refresh_gha_devices()
            GHADevicePage.is_device_exist_device_page(self, device_name=self.device_name)
            GHADevicePage.enter_device_page(self, device_name=self.device_name)
            GHACameraLivePage.verify_camera_live_stream(self)
        except Exception as exc:
            main_error = exc
            if hasattr(BasePage, "capture_failure_screenshot"):
                BasePage.capture_failure_screenshot(
                    self.driver, reason=f"Verification failure: {exc}", force=True, lock=True
                )
            raise
        finally:
            remove_error: Optional[Exception] = None
            try:
                if getattr(session_obj, "_device_removed_in_emergency", False):
                    self._logger.info(
                        "[Post-Test Cleanup] Device was already removed & refreshed by emergency teardown; "
                        "proceeding directly to hardware reset."
                    )
                    session_obj._device_removed_in_emergency = False
                else:
                    try:
                        self.handle_remove_device()
                    except Exception as rem_exc:
                        remove_error = rem_exc
                        if main_error is None and hasattr(BasePage, "capture_failure_screenshot"):
                            BasePage.capture_failure_screenshot(
                                self.driver, reason=f"Remove device failure: {rem_exc}", force=True,
                                lock=True
                            )
                        self._logger.error(
                            f"[Post-Test Cleanup] Failed to remove device via GHA UI ({rem_exc}). "
                            "Proceeding to mandatory Smart plug + ADB factory reset..."
                        )
                    if remove_error is None:
                        try:
                            self.refresh_gha_devices()
                            verify_name = str(
                                getattr(self, "resolved_device_name", None)
                                or getattr(self, "device_name", "")
                                or ""
                            ).strip()
                            if verify_name and hasattr(GHADevicePage,
                                                       "verify_device_removed_from_home"):
                                GHADevicePage.verify_device_removed_from_home(self, verify_name)
                        except AssertionError as verify_exc:
                            remove_error = verify_exc
                            if main_error is None and hasattr(BasePage,
                                                              "capture_failure_screenshot"):
                                BasePage.capture_failure_screenshot(
                                    self.driver,
                                    reason=f"Remove device confirmation failure: {verify_exc}",
                                    force=True,
                                    lock=True,
                                )
                            self._logger.error(f"[Post-Test Cleanup] {verify_exc}")
                        except Exception as refresh_exc:
                            self._logger.warning(
                                f"[Post-Test Cleanup] Refresh / verify GHA devices failed: {refresh_exc}")
            finally:
                GHASession.reset_target_device(self, reason="post-test cleanup")
            if remove_error is not None and main_error is None:
                raise remove_error

    def handle_remove_device(self) -> None:
        """Navigate to Settings and completely remove/unpair the camera device."""
        self._logger.info("Start test case: remove device")
        GHADeviceSettingPage.get_device_information(self)
        GHADeviceSettingPage.click_remove_device_btn(self)
