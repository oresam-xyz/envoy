"""
Unit tests for CaptchaSolver (2captcha-based, Phase Indeed).

All tests are pure-unit — no real browser, no network calls.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from envoy.captcha.solver import CaptchaSolver, CaptchaSolverError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def run(coro):
    return asyncio.run(coro)


def make_solver(api_key: str = "test-key") -> CaptchaSolver:
    solver = CaptchaSolver()
    solver._api_key = api_key
    return solver


def make_frame(tile_count: int = 9) -> MagicMock:
    frame = MagicMock()
    tiles_locator = MagicMock()
    tiles_locator.count = AsyncMock(return_value=tile_count)

    def nth(index):
        tile = MagicMock()
        tile.bounding_box = AsyncMock(
            return_value={"x": index * 100.0, "y": 0.0, "width": 100.0, "height": 100.0}
        )
        tile.click = AsyncMock()
        return tile

    tiles_locator.nth = nth
    frame.locator = MagicMock(return_value=tiles_locator)
    frame.page = MagicMock()
    frame.page.mouse = MagicMock()
    frame.page.mouse.click = AsyncMock()
    return frame


# ---------------------------------------------------------------------------
# _solve_via_2captcha — response parsing
# ---------------------------------------------------------------------------

def _mock_2captcha(indices: list[int], error: str | None = None):
    """Return a respx-compatible mock for the 2captcha REST API."""
    import respx
    from httpx import Response

    create_resp = {"errorId": 0, "taskId": 123456}
    if error:
        result_resp = {"errorId": 1, "errorCode": error, "errorDescription": error}
    else:
        result_resp = {"errorId": 0, "status": "ready", "solution": {"click": indices}}

    router = respx.MockRouter(assert_all_called=False)
    router.post("https://api.2captcha.com/createTask").mock(
        return_value=Response(200, json=create_resp)
    )
    router.post("https://api.2captcha.com/getTaskResult").mock(
        return_value=Response(200, json=result_resp)
    )
    return router


class TestSolveVia2Captcha:
    def test_returns_indices_from_solution(self):
        solver = make_solver()
        with _mock_2captcha([1, 3, 7]), patch("asyncio.sleep", new_callable=AsyncMock):
            result = run(solver._solve_via_2captcha(b"img", "bicycles", 3, 3))
        assert result == [1, 3, 7]

    def test_single_tile(self):
        solver = make_solver()
        with _mock_2captcha([5]), patch("asyncio.sleep", new_callable=AsyncMock):
            result = run(solver._solve_via_2captcha(b"img", "cars", 3, 3))
        assert result == [5]

    def test_empty_solution(self):
        solver = make_solver()
        with _mock_2captcha([]), patch("asyncio.sleep", new_callable=AsyncMock):
            result = run(solver._solve_via_2captcha(b"img", "buses", 3, 3))
        assert result == []

    def test_api_error_raises(self):
        solver = make_solver()
        with _mock_2captcha([], error="ERROR_WRONG_USER_KEY"), \
             patch("asyncio.sleep", new_callable=AsyncMock), \
             pytest.raises(CaptchaSolverError):
            run(solver._solve_via_2captcha(b"img", "cars", 3, 3))

    def test_4x4_passes_correct_dimensions(self):
        solver = make_solver()
        captured = {}

        import respx
        from httpx import Response

        with respx.mock:
            respx.post("https://api.2captcha.com/createTask").mock(
                side_effect=lambda req: (
                    captured.update(req.content and __import__('json').loads(req.content).get("task", {})),
                    Response(200, json={"errorId": 0, "taskId": 1})
                )[-1]
            )
            respx.post("https://api.2captcha.com/getTaskResult").mock(
                return_value=Response(200, json={"errorId": 0, "status": "ready", "solution": {"click": [1]}})
            )
            with patch("asyncio.sleep", new_callable=AsyncMock):
                run(solver._solve_via_2captcha(b"img", "motorcycles", 4, 4))

        assert captured.get("rows") == 4
        assert captured.get("columns") == 4


# ---------------------------------------------------------------------------
# solve() — no API key raises CaptchaSolverError
# ---------------------------------------------------------------------------

class TestSolveNoApiKey:
    def test_raises_if_no_key_and_challenge_appears(self):
        solver = make_solver(api_key=None)

        checkbox_frame = MagicMock()
        checkbox_frame.click = AsyncMock()

        async def is_solved_false(f):
            return False

        async def fake_find_checkbox(page):
            return checkbox_frame

        async def fake_find_challenge(page):
            return make_frame()

        solver._find_checkbox_frame = fake_find_checkbox
        solver._find_challenge_frame = fake_find_challenge
        solver._is_solved = is_solved_false

        with pytest.raises(CaptchaSolverError, match="twocaptcha_api_key"):
            run(solver.solve(MagicMock()))

    def test_no_captcha_returns_true_without_key(self):
        solver = make_solver(api_key=None)

        async def no_frame(page):
            return None

        solver._find_checkbox_frame = no_frame
        result = run(solver.solve(MagicMock()))
        assert result is True


# ---------------------------------------------------------------------------
# _click_tiles — position jitter + bounds
# ---------------------------------------------------------------------------

class TestClickTiles:
    def test_clicks_correct_count(self):
        solver = make_solver()
        frame = make_frame(tile_count=9)
        with patch("asyncio.sleep", new_callable=AsyncMock):
            run(solver._click_tiles(frame, [1, 3, 5]))
        assert frame.page.mouse.click.call_count == 3

    def test_ignores_out_of_range(self):
        solver = make_solver()
        frame = make_frame(tile_count=9)
        with patch("asyncio.sleep", new_callable=AsyncMock):
            run(solver._click_tiles(frame, [0, 5, 10]))
        assert frame.page.mouse.click.call_count == 1

    def test_empty_indices_clicks_nothing(self):
        solver = make_solver()
        frame = make_frame(tile_count=9)
        with patch("asyncio.sleep", new_callable=AsyncMock):
            run(solver._click_tiles(frame, []))
        assert frame.page.mouse.click.call_count == 0

    def test_click_within_inner_60_percent(self):
        solver = make_solver()
        frame = make_frame(tile_count=9)
        clicked = []

        async def capture(x, y):
            clicked.append((x, y))

        frame.page.mouse.click = capture
        with patch("asyncio.sleep", new_callable=AsyncMock):
            run(solver._click_tiles(frame, [1]))

        assert len(clicked) == 1
        x, y = clicked[0]
        assert 20 <= x <= 80, f"x={x} outside jitter bounds"
        assert 20 <= y <= 80, f"y={y} outside jitter bounds"

    def test_click_is_randomised(self):
        solver = make_solver()
        xs = []
        for _ in range(20):
            frame = make_frame(tile_count=9)
            captured = []
            async def capture(x, y): captured.append(x)
            frame.page.mouse.click = capture
            with patch("asyncio.sleep", new_callable=AsyncMock):
                run(solver._click_tiles(frame, [1]))
            xs.extend(captured)
        assert len(set(round(x, 2) for x in xs)) > 1

    def test_4x4_clicks_index_16(self):
        solver = make_solver()
        frame = make_frame(tile_count=16)
        with patch("asyncio.sleep", new_callable=AsyncMock):
            run(solver._click_tiles(frame, [1, 16]))
        assert frame.page.mouse.click.call_count == 2


# ---------------------------------------------------------------------------
# solve_cloudflare_turnstile
# ---------------------------------------------------------------------------

def _mock_turnstile(token: str = "cf-token-abc", error: str | None = None):
    import respx
    from httpx import Response

    create_resp = {"errorId": 0, "taskId": 999}
    if error:
        result_resp = {"errorId": 1, "errorCode": error, "errorDescription": error}
    else:
        result_resp = {"errorId": 0, "status": "ready", "solution": {"token": token}}

    router = respx.MockRouter(assert_all_called=False)
    router.post("https://api.2captcha.com/createTask").mock(
        return_value=Response(200, json=create_resp)
    )
    router.post("https://api.2captcha.com/getTaskResult").mock(
        return_value=Response(200, json=result_resp)
    )
    return router


class TestSolveCloudflareTurnstile:
    def _make_page(self, sitekey: str | None, inject_ok: bool = True):
        page = MagicMock()
        page.url = "https://za.indeed.com/jobs"
        page.evaluate = AsyncMock(side_effect=[sitekey, inject_ok])
        return page

    def test_no_turnstile_returns_true(self):
        solver = make_solver()
        page = self._make_page(sitekey=None)
        result = run(solver.solve_cloudflare_turnstile(page))
        assert result is True

    def test_solves_and_injects_token(self):
        solver = make_solver()
        page = self._make_page(sitekey="0x4AAAAAABtest", inject_ok=True)
        with _mock_turnstile("my-cf-token"), patch("asyncio.sleep", new_callable=AsyncMock):
            result = run(solver.solve_cloudflare_turnstile(page))
        assert result is True
        # Second evaluate call should have received the token
        calls = page.evaluate.call_args_list
        assert "my-cf-token" in calls[1].args

    def test_api_error_raises(self):
        solver = make_solver()
        page = self._make_page(sitekey="0x4AAAAAABtest")
        with _mock_turnstile(error="ERROR_WRONG_USER_KEY"), \
             patch("asyncio.sleep", new_callable=AsyncMock), \
             pytest.raises(CaptchaSolverError):
            run(solver.solve_cloudflare_turnstile(page))

    def test_no_api_key_raises(self):
        solver = make_solver(api_key=None)
        page = self._make_page(sitekey="0x4AAAAAABtest")
        with pytest.raises(CaptchaSolverError, match="twocaptcha_api_key"):
            run(solver.solve_cloudflare_turnstile(page))
