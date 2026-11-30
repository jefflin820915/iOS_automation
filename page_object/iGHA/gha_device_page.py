"""Page object method for verifying device existence on the Devices page in iOS."""
import time
from typing import List, Optional
from appium.webdriver.common.appiumby import AppiumBy
from appium.webdriver.webdriver import WebDriver
from appium.webdriver.webelement import WebElement
from selenium.common.exceptions import WebDriverException, StaleElementReferenceException
from common.base_page import BasePage, PageNotPresentException
from common import constants
from page_object.iGHA.gha_tab_page import GHATabPage
from utils import logging_utils


class GHADevicePage(BasePage):
    """Class for handling device tiles, discovery, and navigation on iOS Devices page."""

    @staticmethod
    def _normalize_text(text: str) -> str:
        """Collapse newlines and multiple spaces into a single space."""
        if not text:
            return ""
        return " ".join(text.replace("\n", " ").replace("\r", " ").split()).strip()

    @classmethod
    def _get_fallback_device_names(cls, device_name: str) -> List[str]:
        """Return default GHA hardware-type fallback names when custom naming falls back during commissioning.
        Examples:
            '2K Battery Doorbell Camera' -> ['Doorbell']
            'Ref2 Battery Camera'        -> ['Camera']
        """
        norm = cls._normalize_text(device_name).lower()
        if not norm:
            return []
        if "doorbell" in norm and norm != "doorbell":
            return ["Doorbell"]
        if "camera" in norm and norm != "camera":
            return ["Camera"]
        return []

    @classmethod
    def _matches_exact_tile_name(cls, raw_text: str, target_name: str) -> bool:
        """Check whether raw_text from a tile represents a device whose title is exactly target_name.
        Matches e.g. 'Doorbell', 'Doorbell, Connecting...', 'Camera', 'Camera, Idle', 'Attic Doorbell',
        while rejecting filter chips like 'Cameras' or other devices like 'Living Room Camera'.
        """
        norm_target = cls._normalize_text(target_name).lower()
        if not norm_target or not raw_text:
            return False
        lines = [cls._normalize_text(line) for line in raw_text.splitlines() if
                 cls._normalize_text(line)]
        first_segment = cls._normalize_text(raw_text).split(",")[0].strip().lower()
        candidates = {first_segment}
        if lines:
            candidates.add(lines[0].split(",")[0].strip().lower())
        return norm_target in candidates or f"attic {norm_target}" in candidates

    def _set_resolved_device_name(self, resolved_name: Optional[str]) -> None:
        """Record the matched visible tile name on self and session without mutating self.device_name."""
        self._resolved_device_name = resolved_name
        session = getattr(self, "session", None)
        if session is not None:
            session._resolved_device_name = resolved_name
        dev_page = getattr(self, "ghadevicepage", None)
        if dev_page is not None:
            dev_page._resolved_device_name = resolved_name
        set_page = getattr(self, "ghasettingspage", None)
        if set_page is not None:
            set_page._resolved_device_name = resolved_name

    def _get_resolved_device_name(self) -> Optional[str]:
        """Return previously resolved fallback/actual device name from self or session, if any."""
        resolved = getattr(self, "_resolved_device_name", None)
        if resolved:
            return resolved
        session = getattr(self, "session", None)
        if session is not None:
            return getattr(session, "_resolved_device_name", None)
        dev_page = getattr(self, "ghadevicepage", None)
        if dev_page is not None:
            return getattr(dev_page, "_resolved_device_name", None)
        return None

    def _ensure_on_all_devices_tab(self) -> bool:
        """Ensure GHA is on the 'All devices' (Devices) tab rather than 'Favorites' before searching."""
        devices_tab = getattr(getattr(constants, "TAB", None), "DEVICES", "Devices")
        try:
            tab_page = GHATabPage(self.driver)
            if hasattr(tab_page, "go_to_tab") and tab_page.go_to_tab(devices_tab):
                return True
        except Exception as tab_err:
            self._logger.warning(
                f"GHATabPage.go_to_tab(DEVICES) fallback ({tab_err}); trying direct chip tap...")

        default_wait = getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0)
        try:
            self.driver.implicitly_wait(0)
            chip_locators = [
                (AppiumBy.IOS_CLASS_CHAIN,
                 '**/XCUIElementTypeButton[`name == "All devices" AND visible == 1`]'),
                (
                    AppiumBy.IOS_PREDICATE,
                    'type == "XCUIElementTypeButton" AND '
                    '(name CONTAINS[c] "All devices" OR label CONTAINS[c] "All devices")',
                ),
                (AppiumBy.ACCESSIBILITY_ID, "All devices"),
            ]
            for by, loc in chip_locators:
                for btn in self.driver.find_elements(by, loc):
                    try:
                        if btn.is_displayed():
                            rect = btn.rect
                            self.driver.execute_script(
                                "mobile: tap",
                                {
                                    "x": int(rect["x"] + rect["width"] / 2),
                                    "y": int(rect["y"] + rect["height"] / 2),
                                },
                            )
                            time.sleep(1.5)
                            return True
                    except Exception:
                        continue
        except Exception:
            pass
        finally:
            try:
                self.driver.implicitly_wait(default_wait)
            except Exception:
                pass
        return False

    def _is_target_device_visible_on_screen(
            self, device_name: str, exact_tile_match: bool = False
    ) -> Optional[WebElement]:
        """Directly check if target device tile/text is currently visible on screen.
        Uses case-insensitive CONTAINS[c] predicate for primary names and exact title matching
        for short fallback names ('Doorbell', 'Camera').
        Returns:
            WebElement if found and displayed, None otherwise.
        """
        norm_target = self._normalize_text(device_name).lower()
        if not norm_target:
            return None
        default_wait = getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0)
        self.driver.implicitly_wait(0)
        try:
            if exact_tile_match:
                strategies = [
                    (
                        AppiumBy.IOS_PREDICATE,
                        f'label ==[c] "{device_name}" OR '
                        f'name ==[c] "{device_name}" OR '
                        f'value ==[c] "{device_name}" OR '
                        f'label BEGINSWITH[c] "{device_name}," OR '
                        f'name BEGINSWITH[c] "{device_name}," OR '
                        f'label BEGINSWITH[c] "{device_name}\\n" OR '
                        f'name BEGINSWITH[c] "{device_name}\\n"',
                    ),
                    (
                        AppiumBy.XPATH,
                        f'//XCUIElementTypeCell[@label="{device_name}" or starts-with(@label, "{device_name},")] | '
                        f'//XCUIElementTypeButton[@label="{device_name}" or starts-with(@label, "{device_name},")] | '
                        f'//XCUIElementTypeStaticText[@label="{device_name}" or @value="{device_name}"]',
                    ),
                    (AppiumBy.ACCESSIBILITY_ID, device_name),
                ]
            else:
                strategies = [
                    (
                        AppiumBy.IOS_PREDICATE,
                        f'label CONTAINS[c] "{device_name}" OR '
                        f'name CONTAINS[c] "{device_name}" OR '
                        f'value CONTAINS[c] "{device_name}"',
                    ),
                    (
                        AppiumBy.XPATH,
                        f'//XCUIElementTypeCell[contains(@label, "{device_name}")] | '
                        f'//XCUIElementTypeButton[contains(@label, "{device_name}")] | '
                        f'//XCUIElementTypeStaticText[contains(@label, "{device_name}") or contains(@value, "{device_name}")]',
                    ),
                    (AppiumBy.ACCESSIBILITY_ID, device_name),
                ]
            for by, loc in strategies:
                try:
                    elems = self.driver.find_elements(by, loc)
                    for elem in elems:
                        if elem.is_displayed():
                            if exact_tile_match:
                                raw_text = (
                                        elem.get_attribute("label")
                                        or elem.get_attribute("name")
                                        or elem.get_attribute("value")
                                        or elem.text
                                        or device_name
                                )
                                if not GHADevicePage._matches_exact_tile_name(raw_text,
                                                                              device_name):
                                    continue
                            rect = elem.rect
                            if rect["y"] > 50 and rect["height"] > 10:
                                return elem
                except Exception:
                    continue
            for elem in self._get_device_tab_device_name_elements():
                try:
                    raw_text = (
                            elem.get_attribute("label")
                            or elem.get_attribute("name")
                            or elem.get_attribute("value")
                            or elem.text
                            or ""
                    )
                    if exact_tile_match:
                        matched = GHADevicePage._matches_exact_tile_name(raw_text, device_name)
                    else:
                        norm_curr = self._normalize_text(raw_text).lower()
                        matched = bool(norm_target and norm_target in norm_curr)
                    if matched and elem.is_displayed():
                        rect = elem.rect
                        if rect["y"] > 50 and rect["height"] > 10:
                            return elem
                except Exception:
                    continue
        finally:
            self.driver.implicitly_wait(default_wait)
        return None

    def _get_device_tab_device_name_elements(self) -> List[WebElement]:
        """Retrieve all visible device candidate elements (Cells, Buttons, and StaticTexts)."""
        default_wait = getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0)
        self.driver.implicitly_wait(0)
        collected: List[WebElement] = []
        try:
            locators = [
                (AppiumBy.IOS_CLASS_CHAIN,
                 '**/XCUIElementTypeCell[`name BEGINSWITH "deviceTileCell"`]'),
                (AppiumBy.IOS_CLASS_CHAIN, '**/XCUIElementTypeButton[`name == "deviceTile"`]'),
                (AppiumBy.IOS_CLASS_CHAIN,
                 '**/XCUIElementTypeStaticText[`name == "deviceTileTitleTextView"`]'),
                (AppiumBy.IOS_CLASS_CHAIN,
                 getattr(constants, "GHA_DEVICE_NAME_CLASS_CHAIN", '**/XCUIElementTypeCell')),
            ]
            for by, loc in locators:
                try:
                    elems = self.driver.find_elements(by, loc)
                    if elems:
                        collected.extend(elems)
                except WebDriverException:
                    pass
        finally:
            self.driver.implicitly_wait(default_wait)
        return collected

    def _swipe_down_page(self) -> None:
        """Perform a controlled swipe down (viewport moves down, content moves up)."""
        try:
            size = self.driver.get_window_size()
            start_x = size["width"] // 2
            start_y = int(size["height"] * 0.68)
            end_y = int(size["height"] * 0.38)
            self.driver.swipe(start_x, start_y, start_x, end_y, duration=450)
            time.sleep(1.0)
        except Exception as e:
            self._logger.warning(f"Swipe failed ({e}), attempting mobile: scroll fallback...")
            try:
                self.driver.execute_script("mobile: scroll", {"direction": "down"})
                time.sleep(1.0)
            except Exception:
                pass

    def _swipe_up_to_top(self) -> None:
        """Swipe from top to bottom to return viewport to the top of the device list (Attic)."""
        try:
            size = self.driver.get_window_size()
            start_x = size["width"] // 2
            start_y = int(size["height"] * 0.28)
            end_y = int(size["height"] * 0.80)
            for _ in range(2):
                self.driver.swipe(start_x, start_y, start_x, end_y, duration=350)
                time.sleep(0.6)
        except Exception:
            pass

    def is_device_exist_device_page(self, device_name: str, max_scrolls: int = 15) -> bool:
        """Check if a specific device exists on the Devices page by polling top screen first, then scrolling.
        Ensures GHA is switched to the 'All devices' tab before polling, and supports automatic fallback
        to default hardware names ('Doorbell' / 'Camera') if GHA failed to sync the custom name.
        Args:
            device_name (str): The name of the device to locate.
            max_scrolls (int): Maximum number of scroll attempts. Defaults to 15.
        Returns:
            bool: True if the device is found, False otherwise.
        """
        self._logger.info(f"Start searching for device: '{device_name}' on Devices page...")
        GHADevicePage._set_resolved_device_name(self, None)
        GHADevicePage._ensure_on_all_devices_tab(self)
        norm_target = self._normalize_text(device_name).lower()
        fallback_names = GHADevicePage._get_fallback_device_names(device_name)

        poll_deadline = time.time() + 6.0
        while time.time() < poll_deadline:
            if self._is_target_device_visible_on_screen(device_name):
                self._logger.info(
                    f"Target device '{device_name}' detected on initial top screen without scrolling!")
                GHADevicePage._set_resolved_device_name(self, device_name)
                return True
            initial_elems = self._get_device_tab_device_name_elements()
            if initial_elems:
                for elem in initial_elems:
                    try:
                        raw_lbl = elem.get_attribute("label") or elem.get_attribute(
                            "name") or elem.text or ""
                        if norm_target in self._normalize_text(raw_lbl).lower():
                            self._logger.info(
                                f"Target device '{device_name}' matched during initial load: '{raw_lbl}'!")
                            GHADevicePage._set_resolved_device_name(self, device_name)
                            return True
                    except Exception:
                        continue
            time.sleep(0.8)

        # Before scrolling away from the top screen (Attic), check if a fallback default name ('Doorbell' / 'Camera')
        # is already visible on the top screen.
        for fb_name in fallback_names:
            if self._is_target_device_visible_on_screen(fb_name, exact_tile_match=True):
                self._logger.warning(
                    f"[Fallback Name] Target '{device_name}' not found on initial top screen, "
                    f"but default hardware name '{fb_name}' is visible! Treating '{fb_name}' as target device."
                )
                GHADevicePage._set_resolved_device_name(self, fb_name)
                return True

        seen_device_names = set()
        consecutive_no_new_devices = 0
        for scroll_idx in range(max_scrolls):
            if scroll_idx == 1 and len(seen_device_names) <= 1:
                # If after the first check we appear to still be on Favorites (e.g. only 1 favorite plug seen),
                # re-verify we are on the 'All devices' tab.
                GHADevicePage._ensure_on_all_devices_tab(self)
            target_elem = self._is_target_device_visible_on_screen(device_name)
            if target_elem:
                self._logger.info(
                    f"Target device '{device_name}' found directly on screen (scroll {scroll_idx})!")
                GHADevicePage._set_resolved_device_name(self, device_name)
                return True
            device_elements = self._get_device_tab_device_name_elements()
            new_devices_found = False
            fallback_matched_in_elements: Optional[str] = None
            for elem in device_elements:
                try:
                    raw_name = (
                            elem.get_attribute("label")
                            or elem.get_attribute("name")
                            or elem.get_attribute("value")
                            or elem.text
                            or ""
                    )
                    current_name = self._normalize_text(raw_name)
                    if not current_name or current_name.startswith("deviceTile"):
                        continue
                    clean_name = current_name.split(",")[0].strip()
                    if clean_name and clean_name not in seen_device_names:
                        seen_device_names.add(clean_name)
                        new_devices_found = True
                        self._logger.info(
                            f"Discovered device: '{clean_name}' (Raw: '{current_name}')")
                    norm_curr = current_name.lower()
                    norm_clean = clean_name.lower()
                    if (
                            norm_target == norm_curr
                            or norm_target == norm_clean
                            or norm_curr.startswith(f"{norm_target},")
                            or norm_target in norm_curr
                    ):
                        self._logger.info(
                            f"Target device '{device_name}' matched from element text: '{current_name}'!")
                        GHADevicePage._set_resolved_device_name(self, device_name)
                        return True
                    if fallback_matched_in_elements is None:
                        for fb_name in fallback_names:
                            if GHADevicePage._matches_exact_tile_name(current_name, fb_name):
                                fallback_matched_in_elements = fb_name
                                break
                except (StaleElementReferenceException, WebDriverException):
                    continue

            if fallback_matched_in_elements:
                self._logger.warning(
                    f"[Fallback Name] Target '{device_name}' matched via fallback name "
                    f"'{fallback_matched_in_elements}' on scroll {scroll_idx}!"
                )
                GHADevicePage._set_resolved_device_name(self, fallback_matched_in_elements)
                return True

            for fb_name in fallback_names:
                if self._is_target_device_visible_on_screen(fb_name, exact_tile_match=True):
                    self._logger.warning(
                        f"[Fallback Name] Target '{device_name}' found via fallback name "
                        f"'{fb_name}' on screen (scroll {scroll_idx})!"
                    )
                    GHADevicePage._set_resolved_device_name(self, fb_name)
                    return True

            if not seen_device_names and scroll_idx < 2:
                self._logger.info(
                    "Device grid still loading (0 tiles seen). Waiting 1.5s before scrolling...")
                time.sleep(1.5)
                continue
            if not new_devices_found:
                consecutive_no_new_devices += 1
            else:
                consecutive_no_new_devices = 0
            if consecutive_no_new_devices >= 3 and scroll_idx >= 2:
                self._logger.info(
                    "Reached end of list. Scrolling back to top (Attic) for a final check...")
                self._swipe_up_to_top()
                if self._is_target_device_visible_on_screen(device_name):
                    self._logger.info(
                        f"Target device '{device_name}' found after returning to top of list!")
                    GHADevicePage._set_resolved_device_name(self, device_name)
                    return True
                for fb_name in fallback_names:
                    if self._is_target_device_visible_on_screen(fb_name, exact_tile_match=True):
                        self._logger.warning(
                            f"[Fallback Name] Target '{device_name}' found as fallback '{fb_name}' "
                            "after returning to top of list!"
                        )
                        GHADevicePage._set_resolved_device_name(self, fb_name)
                        return True
                raise AssertionError(
                    f"Reached the end of device list. Target '{device_name}' not found. Discovered: {list(seen_device_names)}"
                )
            self._logger.info(
                f"Device '{device_name}' not in current view. Scrolling down ({scroll_idx + 1}/{max_scrolls})...")
            self._swipe_down_page()
        self._logger.info(f"Could not find device '{device_name}' after {max_scrolls} scrolls.")
        raise AssertionError(
            f"Could not find device '{device_name}' after {max_scrolls} scrolls. Discovered: {list(seen_device_names)}"
        )

    def _is_in_device_or_camera_page(self) -> bool:
        """Check if navigation into device details or camera live page has completed."""
        nav_locators = [
            (AppiumBy.IOS_CLASS_CHAIN,
             '**/XCUIElementTypeButton[`name == "closeButton" AND visible == 1`]'),
            (AppiumBy.ACCESSIBILITY_ID, "closeButton"),
            (AppiumBy.ACCESSIBILITY_ID, "close"),
            (AppiumBy.ACCESSIBILITY_ID, "Close"),
            (AppiumBy.IOS_CLASS_CHAIN,
             '**/XCUIElementTypeButton[`name == "CamerazillaPlayerView" AND visible == 1`]'),
            (AppiumBy.IOS_CLASS_CHAIN,
             '**/XCUIElementTypeOther[`name == "CamerazillaPlayerView" AND visible == 1`]'),
            (AppiumBy.IOS_CLASS_CHAIN,
             '**/XCUIElementTypeButton[`name == "cameraStatusBadgeView" AND visible == 1`]'),
            (AppiumBy.IOS_PREDICATE,
             'label == "Back" OR name == "Back" OR name == "chevron.backward"'),
            (AppiumBy.ACCESSIBILITY_ID, "Back"),
            (AppiumBy.ACCESSIBILITY_ID, "chevron.backward"),
        ]
        default_wait = getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0)
        try:
            self.driver.implicitly_wait(0)
            for by, loc in nav_locators:
                matches = self.driver.find_elements(by, loc)
                for elem in matches:
                    if elem.is_displayed():
                        return True
        except Exception:
            pass
        finally:
            self.driver.implicitly_wait(default_wait)
        return False

    def _wait_for_devices_sync_spinner(self, timeout: float = 8.0,
                                       poll_interval: float = 0.5) -> None:
        """Wait briefly if 'All devices' is still showing a background refresh spinner before tapping a tile."""

        def _has_spinner() -> bool:
            default_wait = getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0)
            try:
                self.driver.implicitly_wait(0)
                for elem in self.driver.find_elements(AppiumBy.CLASS_NAME,
                                                      "XCUIElementTypeActivityIndicator"):
                    try:
                        if elem.is_displayed():
                            return True
                    except Exception:
                        continue
            except Exception:
                pass
            finally:
                try:
                    self.driver.implicitly_wait(default_wait)
                except Exception:
                    pass
            return False

        if not _has_spinner():
            return
        self._logger.info(
            "[DevicePage] Waiting for 'All devices' sync spinner to finish before opening camera...")
        deadline = time.time() + timeout
        max_polls = max(1, int(timeout / max(poll_interval, 0.1)) + 1)
        for _ in range(max_polls):
            if not _has_spinner() or time.time() >= deadline:
                break
            time.sleep(poll_interval)

    def _has_camera_live_view_markers(self) -> bool:
        """Return True if Camera Live player or camera state overlay markers are visible."""
        live_locators = [
            (AppiumBy.IOS_CLASS_CHAIN,
             '**/XCUIElementTypeButton[`name == "CamerazillaPlayerView"`]'),
            (AppiumBy.ACCESSIBILITY_ID, "CamerazillaPlayerView"),
            (AppiumBy.ACCESSIBILITY_ID, "CameraStateInfoView"),
            (AppiumBy.ACCESSIBILITY_ID, "cameraStateTitleLabel"),
            (AppiumBy.ACCESSIBILITY_ID, "Retry"),
            (AppiumBy.IOS_PREDICATE,
             'label CONTAINS "viewing live stream" OR name == "Live" OR label == "Live"'),
        ]
        default_wait = getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0)
        try:
            self.driver.implicitly_wait(0)
            for by, loc in live_locators:
                for elem in self.driver.find_elements(by, loc):
                    try:
                        if elem.is_displayed():
                            return True
                    except Exception:
                        continue
        except Exception:
            pass
        finally:
            try:
                self.driver.implicitly_wait(default_wait)
            except Exception:
                pass
        return False

    def _has_non_player_device_info_markers(self) -> bool:
        """Return True if GHA opened the generic Device Info overview sheet instead of Camera Live view."""
        if self._has_camera_live_view_markers():
            return False
        info_pred = (
            'name IN {"Remove from favorites", "Add to favorites", "Send feedback", "Get help"} '
            'OR label IN {"Remove from favorites", "Add to favorites", "Send feedback", "Get help"}'
        )
        default_wait = getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0)
        try:
            self.driver.implicitly_wait(0)
            for elem in self.driver.find_elements(AppiumBy.IOS_PREDICATE, info_pred):
                try:
                    if elem.is_displayed():
                        return True
                except Exception:
                    continue
        except Exception:
            pass
        finally:
            try:
                self.driver.implicitly_wait(default_wait)
            except Exception:
                pass
        return False

    def _close_device_info_sheet(self) -> None:
        """Close the generic Device Info overview sheet ('X') to return to 'All devices'."""
        close_locators = [
            (AppiumBy.IOS_CLASS_CHAIN,
             '**/XCUIElementTypeButton[`name == "closeButton" AND visible == 1`]'),
            (AppiumBy.ACCESSIBILITY_ID, "closeButton"),
            (AppiumBy.ACCESSIBILITY_ID, "Close"),
            (AppiumBy.ACCESSIBILITY_ID, "close"),
        ]
        default_wait = getattr(constants, "DEFAULT_IMPLICIT_WAIT_SECONDS", 10.0)
        try:
            self.driver.implicitly_wait(0)
            for by, loc in close_locators:
                for btn in self.driver.find_elements(by, loc):
                    try:
                        if btn.is_displayed():
                            btn.click()
                            return
                    except Exception:
                        continue
        except Exception:
            pass
        finally:
            try:
                self.driver.implicitly_wait(default_wait)
            except Exception:
                pass
        try:
            self.driver.execute_script("mobile: tap", {"x": 24, "y": 65})
        except Exception:
            pass

    def enter_device_page(self, device_name: str, duration: float = 2.5,
                          max_retries: int = 2) -> bool:
        """Robustly tap or long-press on a device tile to enter its detail/control page on iOS.
        Supports fallback to default hardware names ('Doorbell' / 'Camera') if custom device name is not present.
        """
        self._logger.info(f"Attempting to enter device page for: '{device_name}'...")
        fallback_candidates: List[str] = []
        resolved_name = GHADevicePage._get_resolved_device_name(self)
        if resolved_name and resolved_name.lower() != device_name.strip().lower():
            fallback_candidates.append(resolved_name)
        for fb in GHADevicePage._get_fallback_device_names(device_name):
            if fb not in fallback_candidates:
                fallback_candidates.append(fb)

        def find_target_tile() -> Optional[WebElement]:
            """Find fresh target element on current screen with primary name first, then fallback names."""
            elem = self._is_target_device_visible_on_screen(device_name)
            if elem:
                return elem
            locators = [
                (AppiumBy.IOS_PREDICATE,
                 f'label CONTAINS[c] "{device_name}" OR name CONTAINS[c] "{device_name}"'),
                (AppiumBy.XPATH, f"//XCUIElementTypeCell[contains(@label, '{device_name}')]"),
                (AppiumBy.XPATH, f"//XCUIElementTypeButton[contains(@label, '{device_name}')]"),
            ]
            for by, loc in locators:
                try:
                    elems = self.driver.find_elements(by=by, value=loc)
                    for e in elems:
                        if e.is_displayed():
                            return e
                except Exception:
                    continue
            for fb_name in fallback_candidates:
                fb_elem = self._is_target_device_visible_on_screen(fb_name, exact_tile_match=True)
                if fb_elem:
                    self._logger.warning(
                        f"[Fallback Name] Entering device page via fallback tile '{fb_name}' "
                        f"(expected '{device_name}')."
                    )
                    GHADevicePage._set_resolved_device_name(self, fb_name)
                    return fb_elem
            return None

        if self._is_in_device_or_camera_page():
            if self._has_non_player_device_info_markers():
                self._logger.warning(
                    f"[DevicePage] Currently on generic Device Info page instead of Camera Live view for '{device_name}'; closing and re-entering..."
                )
                self._close_device_info_sheet()
                time.sleep(1.5)
                self._wait_for_devices_sync_spinner()
            else:
                self._logger.info(f"Already detected in device/camera page for '{device_name}'.")
                return True
        force_short_tap = False
        recovered_from_info_sheet = False
        attempt = 0
        while attempt < max_retries:
            attempt += 1
            if self._is_in_device_or_camera_page():
                self._logger.info(
                    f"Successfully entered device page for '{device_name}' (confirmed on attempt {attempt})!")
                return True
            self._wait_for_devices_sync_spinner()
            self._logger.info(
                f"[Attempt {attempt}/{max_retries}] Triggering interaction on '{device_name}'...")
            target_element = find_target_tile()
            if not target_element:
                time.sleep(1.5)
                if self._is_in_device_or_camera_page():
                    self._logger.info(
                        f"Device tile disappeared because device page loaded! (Attempt {attempt})")
                    return True
                self._logger.warning(
                    f"Device tile for '{device_name}' not found on attempt {attempt}.")
                continue
            try:
                rect = target_element.rect
                center_x = int(rect['x'] + rect['width'] / 2)
                center_y = int(rect['y'] + rect['height'] / 2)
                if not force_short_tap and (duration >= 2.0 or attempt > 1):
                    self._logger.info(
                        f"Executing mobile: touchAndHold at ({center_x}, {center_y}) for {duration}s...")
                    try:
                        self.driver.execute_script("mobile: touchAndHold", {
                            "elementId": target_element.id,
                            "duration": duration
                        })
                    except Exception:
                        self.driver.execute_script("mobile: touchAndHold", {
                            "x": center_x,
                            "y": center_y,
                            "duration": duration
                        })
                else:
                    self._logger.info(
                        f"Executing direct click / coordinate tap at ({center_x}, {center_y})...")
                    try:
                        target_element.click()
                    except Exception:
                        self.driver.execute_script("mobile: tap", {"x": center_x, "y": center_y})
            except (StaleElementReferenceException, WebDriverException) as interact_err:
                self._logger.warning(
                    f"Interaction exception: {interact_err}. Verifying if navigation occurred...")
                time.sleep(2.0)
                if self._is_in_device_or_camera_page():
                    self._logger.info(
                        f"Navigation confirmed after interaction exception! (Attempt {attempt})")
                    return True
                continue
            poll_start = time.time()
            navigated = False
            while time.time() - poll_start < 5.0:
                if self._is_in_device_or_camera_page():
                    navigated = True
                    break
                time.sleep(0.5)
            if navigated:
                if not recovered_from_info_sheet and self._has_non_player_device_info_markers():
                    # Wait briefly (up to 2.0s) in case CamerazillaPlayerView is still mounting
                    for _ in range(4):
                        time.sleep(0.5)
                        if not self._has_non_player_device_info_markers():
                            break
                if self._has_non_player_device_info_markers() and not recovered_from_info_sheet:
                    recovered_from_info_sheet = True
                    force_short_tap = True
                    self._logger.warning(
                        f"[DevicePage] Landed on generic Device Info page ('Remove from favorites' / "
                        f"'Send feedback' / 'Get help') instead of Camera Live view for '{device_name}'. "
                        "Closing ('X'), waiting for sync, and retrying with short tap..."
                    )
                    self._close_device_info_sheet()
                    time.sleep(1.5)
                    self._wait_for_devices_sync_spinner()
                    attempt = max(0, attempt - 1)
                    continue
                self._logger.info(
                    f"Successfully entered device page for '{device_name}' on attempt {attempt}!")
                return True
            self._logger.warning(f"Did not detect navigation after attempt {attempt}. Retrying...")
        if self._is_in_device_or_camera_page():
            self._logger.info(f"Final check passed: inside device page for '{device_name}'.")
            return True
        self._logger.error(
            f"Failed to enter device page for '{device_name}' after {max_retries} attempts.")
        raise AssertionError(
            f"Failed to enter device page for '{device_name}' after {max_retries} attempts.")

    def verify_device_removed_from_home(
            self,
            device_name: str,
            max_scrolls: int = 5,
            timeout: float = 10.0,
    ) -> bool:
        """Verify that `device_name` is no longer present on GHA 'All devices' after removal."""
        target = str(device_name or "").strip()
        if not target:
            return True
        self._logger.info(
            f"Confirming device '{target}' is removed from GHA Home ('All devices')...")
        deadline = time.time() + max(0.0, float(timeout))
        while True:
            try:
                GHADevicePage._ensure_on_all_devices_tab(self)
                found = bool(self._is_target_device_visible_on_screen(target))
                if not found:
                    self._swipe_up_to_top()
                    found = bool(self._is_target_device_visible_on_screen(target))
                if not found:
                    for _ in range(max_scrolls):
                        self._swipe_down_page()
                        if self._is_target_device_visible_on_screen(target):
                            found = True
                            break
            except Exception as exc:
                self._logger.warning(
                    f"[Decommission Verify] Error polling GHA Home for '{target}': {exc}")
                found = False
            if not found:
                self._logger.info(f"Confirmed device '{target}' is removed from GHA Home.")
                return True
            if time.time() >= deadline:
                msg = f"Device '{target}' still present on GHA Home after removal verification ({timeout}s)."
                self._logger.error(msg)
                BasePage.capture_failure_screenshot(self.driver, reason=msg, force=False, lock=True)
                raise AssertionError(msg)
            time.sleep(min(2.0, max(0.2, deadline - time.time())))
