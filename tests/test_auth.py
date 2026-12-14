import os
from unittest.mock import patch

from strava_db import auth
from tests.fixtures import TemporaryProject


class Authorization(TemporaryProject):
    def test_token_rotation(self):
        auth.TOKEN.write_text('{"client_id":"1","refresh_token":"old"}')
        with (
            patch.dict(os.environ, STRAVA_CLIENT_ID="1", STRAVA_CLIENT_SECRET="example"),
            patch.object(
                auth,
                "request",
                return_value={"access_token": "ok", "refresh_token": "new", "expires_at": 4102444800},
            ) as request,
        ):
            self.assertEqual(auth.access_token(), "ok")
            self.assertIn("new", auth.TOKEN.read_text())
            self.assertEqual(auth.access_token(), "ok")
            request.assert_called_once()

    def test_browser_callback(self):
        from concurrent.futures import ThreadPoolExecutor
        from urllib.parse import parse_qs, urlencode, urlsplit
        from urllib.request import urlopen

        def browser(url):
            params = parse_qs(urlsplit(url).query)
            query = urlencode({"code": "example", "scope": params["scope"][0], "state": params["state"][0]})
            return urlopen(params["redirect_uri"][0] + "?" + query, timeout=3).close()

        with (
            ThreadPoolExecutor(max_workers=1) as pool,
            patch.object(auth.webbrowser, "open", side_effect=lambda url: pool.submit(browser, url)),
        ):
            self.assertEqual(auth.authorize("42"), "example")
