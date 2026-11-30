"""Test cases for iGHA (Google Home App) on iOS using Class-based structure."""

from common import constants
from common.base_page import BasePage
from common.base_test import BaseTestCase
from page_object.iGHA import gha_session
from utils import logging_utils

logger = logging_utils.get_logger(__name__, "testcase_igha")


class TestGHAHome(BaseTestCase):
    """End-to-end camera Matter commissioning, OOBE, Live Stream, and Cambrionix reset suite for iGHA."""

    def test_add_camera_device_and_oobe(self) -> None:
        """Commission camera in GHA, verify OOBE & 60s live stream, remove from Home, and power off."""
        logger.info("Start test case: add camera device and oobe")
        sess = gha_session.GHASession._resolve_session(self)
        sess._device_reset_done_in_run = False
        sess._device_removed_in_emergency = False
        sess._gha_commissioning_reached = False
        test_failed = False
        try:
            assert gha_session.GHASession.stop_gha(self)
            assert gha_session.GHASession.start_gha(self), "Failed to start Google Home App"
            tab_devices = getattr(getattr(constants, "TAB", None), "DEVICES", "Devices")
            gha_session.GHATabPage.go_to_tab(self, tab_devices)
            gha_session.GHASession.refresh_gha_devices(self)
            gha_session.GHASession.cleanup_leftover_device_if_present(self)
            gha_session.GHAHomePage.click_add_devices_button(self)
            gha_session.GHASession.handle_device_selection_steps(self)
            sess._gha_commissioning_reached = True
            gha_session.GHASession.pair_device_with_pairing_code(self)
            gha_session.GHASession.handle_setup_requirement_pages(self)
            gha_session.GHASession.handle_pairing_until_device_connected(self)
            gha_session.GHASession.handle_verify_camera_live_stream_and_remove(self)
            assert gha_session.GHASession.stop_gha(self)
        except Exception as exc:
            test_failed = True
            if getattr(self, "driver", None) is not None:
                try:
                    BasePage.capture_failure_screenshot(
                        self.driver, reason=f"iGHA failure: {exc}", force=False, lock=True
                    )
                except Exception:
                    pass
            raise
        finally:
            if test_failed and not getattr(sess, "_device_reset_done_in_run", False):
                if getattr(sess, "_gha_commissioning_reached", False) and not getattr(
                        sess, "_device_removed_in_emergency", False
                ):
                    logger.warning(
                        "[Post-Test Cleanup] Checking iGHA for leftover paired device before hardware reset..."
                    )
                    try:
                        gha_session.GHASession.cleanup_leftover_device_if_present(self)
                    except Exception as rem_err:
                        logger.warning(
                            f"[Post-Test Cleanup] Emergency UI removal warning: {rem_err}")
                logger.warning(
                    "[Post-Test Cleanup] iGHA test failed before live/remove stage; "
                    "running post-test hardware reset..."
                )
                try:
                    gha_session.GHASession.reset_target_device(self, reason="test failure cleanup")
                except Exception as reset_err:
                    logger.error(f"[Post-Test Cleanup] Failure-path reset error: {reset_err}")
                try:
                    gha_session.GHASession.stop_gha(self)
                except Exception:
                    pass
