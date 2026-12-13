"""Tests for HMAC web auth tokens, whitelist access control, and rate limiter."""

import unittest

from voice_bot.auth_tokens import create_web_token, verify_web_token
from voice_bot.rate_limiter import AccessController, SlidingWindowRateLimiter


class AuthAndRateLimitTests(unittest.TestCase):
    def test_web_token_valid_and_expired_and_tampered(self) -> None:
        secret = "super-secret-hmac-key"
        token = create_web_token(123456789, secret, ttl_sec=60, now=1000)

        self.assertEqual(verify_web_token(token, secret, now=1030), 123456789)
        self.assertIsNone(verify_web_token(token, secret, now=1061))
        self.assertIsNone(verify_web_token(token, "wrong-secret", now=1010))
        self.assertIsNone(verify_web_token(token + "x", secret, now=1010))
        self.assertIsNone(verify_web_token("invalid-token", secret, now=1010))

    def test_access_controller_public_vs_whitelist(self) -> None:
        public = AccessController()
        self.assertTrue(public.is_public_mode)
        self.assertTrue(public.is_allowed(999))
        self.assertFalse(public.is_allowed(0))

        private = AccessController({111, 222})
        self.assertFalse(private.is_public_mode)
        self.assertTrue(private.is_allowed(111))
        self.assertFalse(private.is_allowed(333))

    def test_sliding_window_rate_limiter(self) -> None:
        limiter = SlidingWindowRateLimiter(max_requests=2, window_sec=10)
        self.assertEqual(limiter.check_and_consume(1, now=100.0), (True, 0))
        self.assertEqual(limiter.check_and_consume(1, now=102.0), (True, 0))

        allowed, retry_after = limiter.check_and_consume(1, now=103.0)
        self.assertFalse(allowed)
        self.assertGreaterEqual(retry_after, 7)

        # Different user is unaffected
        self.assertEqual(limiter.check_and_consume(2, now=103.0), (True, 0))

        # After window passes, user 1 is allowed again
        self.assertEqual(limiter.check_and_consume(1, now=111.0), (True, 0))


if __name__ == "__main__":
    unittest.main()
