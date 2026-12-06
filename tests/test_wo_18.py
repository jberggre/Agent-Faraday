"""WO-18 — Wall detection flags ordinary pages · browser_fallback.py:26-77 · M · measured

Defect. Bare sign in, log in, /login, checkout are matched against one concatenated
url+title+html+text. Probes: a docs page with a "Log in" nav link → login; a shop
page saying "Checkout in 2 clicks" → payment. A false positive halts the task and
pings the owner.

Fix. Require structural evidence: a password input inside a form, a captcha script
host, a card-number field. Score title and URL separately from body text.

Test. Two false-positive fixtures (nav link, marketing copy) and three true positives
(login form, captcha iframe, card form).
"""
from __future__ import annotations

from faraday_ops.browser_fallback import detect_wall


# ======================================================================
# False-positive fixtures — must NOT trigger a wall detection
# ======================================================================


class TestFalsePositives:
    """Pages that mention login/payment keywords but are not walls."""

    def test_nav_link_with_log_in_text(self):
        """A docs page with a 'Log in' navigation link should not be flagged."""
        html = (
            '<nav><a href="/docs">Documentation</a> '
            '<a href="/account">Log in</a></nav>'
            '<main><h1>Welcome to our docs</h1></main>'
        )
        wall, reason = detect_wall(
            url="https://docs.example.com/guide",
            title="Getting Started — Example Docs",
            html=html,
            text="Welcome to our docs. Log in to save your progress.",
        )
        assert wall == "", f"False positive: got {wall!r} — {reason}"

    def test_marketing_copy_with_checkout(self):
        """A shop page saying 'Checkout in 2 clicks' is marketing, not a wall."""
        html = (
            '<main>'
            '<h1>Our Products</h1>'
            '<p>Checkout in 2 clicks — fast and easy!</p>'
            '<ul><li><a href="/product/1">Widget</a></li></ul>'
            '</main>'
        )
        wall, reason = detect_wall(
            url="https://shop.example.com/products",
            title="Shop — Example Store",
            html=html,
            text="Checkout in 2 clicks. Browse our products.",
        )
        assert wall == "", f"False positive: got {wall!r} — {reason}"


# ======================================================================
# True-positive fixtures — MUST trigger a wall detection
# ======================================================================


class TestTruePositives:
    """Pages that contain structural evidence of a wall."""

    def test_login_form_with_password_input(self):
        """A page with a password input field inside a form is a login wall."""
        html = (
            '<form action="/auth" method="post">'
            '<label>Email</label>'
            '<input type="email" name="email">'
            '<label>Password</label>'
            '<input type="password" name="password">'
            '<button type="submit">Sign in</button>'
            '</form>'
        )
        wall, reason = detect_wall(
            url="https://example.com/",
            title="Welcome",
            html=html,
            text="Welcome to our site.",
        )
        assert wall == "login", f"Expected login wall, got {wall!r} — {reason}"

    def test_captcha_iframe(self):
        """A page embedding a reCAPTCHA iframe is a captcha wall."""
        html = (
            '<form action="/submit" method="post">'
            '<input type="text" name="comment">'
            '</form>'
            '<iframe src="https://www.google.com/recaptcha/api2/anchor">'
            '</iframe>'
        )
        wall, reason = detect_wall(
            url="https://example.com/blog/post-1",
            title="My Blog Post",
            html=html,
            text="Leave a comment below.",
        )
        assert wall == "captcha", f"Expected captcha wall, got {wall!r} — {reason}"

    def test_card_number_payment_form(self):
        """A page with a card-number input field is a payment wall."""
        html = (
            '<form action="/pay" method="post">'
            '<label>Card Number</label>'
            '<input type="text" name="card_number">'
            '<label>CVV</label>'
            '<input type="text" name="cvv">'
            '<button type="submit">Pay now</button>'
            '</form>'
        )
        wall, reason = detect_wall(
            url="https://shop.example.com/checkout",
            title="Checkout",
            html=html,
            text="Complete your purchase.",
        )
        assert wall == "payment", f"Expected payment wall, got {wall!r} — {reason}"


# ======================================================================
# Edge cases
# ======================================================================


class TestEdgeCases:
    """Boundary conditions for the detection logic."""

    def test_captcha_keyword_in_title_only(self):
        """A captcha keyword in the title alone should still trigger."""
        wall, reason = detect_wall(
            url="https://example.com/",
            title="Please solve this reCAPTCHA",
            html="<p>No form here.</p>",
            text="",
        )
        assert wall == "captcha"

    def test_payment_keyword_in_url_only(self):
        """A payment keyword in the URL alone should still trigger."""
        wall, reason = detect_wall(
            url="https://shop.example.com/checkout",
            title="Products",
            html="<p>Browse our items.</p>",
            text="",
        )
        assert wall == "payment"

    def test_login_keyword_in_url_only(self):
        """A /login URL path alone should still trigger."""
        wall, reason = detect_wall(
            url="https://example.com/login",
            title="Welcome",
            html="<p>Just a landing page.</p>",
            text="",
        )
        assert wall == "login"

    def test_clean_page_no_match(self):
        """A normal page with no wall indicators returns empty."""
        wall, reason = detect_wall(
            url="https://example.com/about",
            title="About Us",
            html="<main><h1>About our company</h1></main>",
            text="We are a fictional company.",
        )
        assert wall == ""
        assert reason == ""

    def test_autocomplete_cc_number_detected(self):
        """An input with autocomplete='cc-number' is a payment wall."""
        html = (
            '<form action="/pay" method="post">'
            '<input type="text" name="card" autocomplete="cc-number">'
            '</form>'
        )
        wall, reason = detect_wall(
            url="https://shop.example.com/pay",
            title="Payment",
            html=html,
            text="",
        )
        assert wall == "payment"

    def test_login_keyword_in_text_only_no_match(self):
        """'Log in' appearing only in body text (no structural evidence) should not trigger."""
        wall, reason = detect_wall(
            url="https://example.com/guide",
            title="User Guide",
            html="<main><p>To log in, visit /account and click Sign in.</p></main>",
            text="To log in, visit /account and click Sign in.",
        )
        assert wall == "", f"False positive: got {wall!r} — {reason}"
