import io
import json
import unittest
import urllib.error
from unittest import mock

from src.asset_factory import vlm_qc_audit as v


class CallVlmRequestTests(unittest.TestCase):
    def _capture(self, responses, **kw):
        bodies = []

        def fake_urlopen(req, timeout=0):
            bodies.append(json.loads(req.data))
            r = responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return io.BytesIO(json.dumps(r).encode())

        with mock.patch.object(v.urllib.request, "urlopen", fake_urlopen):
            res = v.call_vlm("http://x/v1", "m", "u", None, 5, **kw)
        return bodies, res

    OK = {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]}

    def test_reasoning_none_disables_thinking_and_sends_schema_with_2048_floor(self):
        bodies, res = self._capture([self.OK], max_tokens=1500, reasoning_effort="none", json_schema=v.VERDICT_JSON_SCHEMA)
        b = bodies[0]
        self.assertEqual(b["reasoning_effort"], "none")
        self.assertEqual(b["chat_template_kwargs"], {"enable_thinking": False})
        self.assertGreaterEqual(b["max_tokens"], 2048)
        self.assertEqual(b["response_format"]["json_schema"]["schema"]["type"], "object")
        self.assertTrue(res["ok"])

    def test_http_400_retries_without_response_format(self):
        err = urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b"unsupported"))
        bodies, res = self._capture([err, self.OK], reasoning_effort="none", json_schema=v.VERDICT_JSON_SCHEMA)
        self.assertNotIn("response_format", bodies[1])
        self.assertTrue(res["ok"])


if __name__ == "__main__":
    unittest.main()
