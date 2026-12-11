import json
from pathlib import Path

import pytest

import config
from services import email_service


@pytest.fixture
def email_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_BASE_DIR", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG", {}, raising=False)
    monkeypatch.setattr(email_service, "AGENT_EXPORTS", tmp_path / "agent_workspace" / "exports")
    monkeypatch.setattr(email_service, "COLLECTED_DATA", tmp_path / "collected_data")
    monkeypatch.setattr(email_service, "_last_test", {"at": 0.0})
    return tmp_path


def sample_config():
    return {
        "provider": "resend",
        "defaultTo": "owner@example.com",
        "recipients": [{"name": "alice", "email": "alice@example.com"}],
        "selectedRecipients": ["alice"],
        "resend": {"apiKey": "re_secret", "from": "lab@example.com"},
        "smtp": {"host": "", "port": 465, "secure": True, "user": "", "pass": "", "from": ""},
        "webhook": {"url": "", "token": ""},
    }


def test_saved_config_is_stored_locally_and_secrets_are_masked(email_env):
    email_service.save_settings(sample_config())

    settings = email_service.public_settings()
    assert settings["provider"] == "resend"
    assert settings["recipients"][0]["name"] == "alice"
    assert settings["resend"]["apiKeyConfigured"] is True
    assert "apiKey" not in settings["resend"]
    assert "re_secret" not in json.dumps(settings)
    saved = json.loads((email_env / "config.local.json").read_text(encoding="utf-8"))
    assert saved["email"]["resend"]["apiKey"] == "re_secret"


def test_save_preserves_secret_when_blank_and_validates_recipients(email_env):
    email_service.save_settings(sample_config())
    updated = email_service.save_settings({
        "provider": "resend",
        "recipients": [
            {"name": "alice", "email": "alice@example.com"},
            {"name": "bob", "email": "bob@example.com"},
        ],
        "selectedRecipients": ["bob"],
        "resend": {"from": "lab@example.com", "apiKey": ""},
    })
    assert updated["resend"]["apiKeyConfigured"] is True
    assert updated["selectedRecipients"] == ["bob"]
    with pytest.raises(email_service.EmailConfigError, match="both name and email"):
        email_service.save_settings({"recipients": [{"name": "empty", "email": ""}]})
    with pytest.raises(email_service.EmailConfigError, match="selectedRecipients not found"):
        email_service.save_settings({"selectedRecipients": ["missing"]})


def test_recipient_resolution_and_attachment_allowlist(email_env):
    email_service.save_settings(sample_config())
    email_env.joinpath("agent_workspace", "exports").mkdir(parents=True)
    email_env.joinpath("agent_workspace", "exports", "report.txt").write_text("ok", encoding="utf-8")
    email_env.joinpath("secret.txt").write_text("no", encoding="utf-8")
    cfg = email_service._load()
    assert email_service.resolve_recipients(cfg) == ["alice@example.com"]
    assert email_service._attachment_paths([str(email_env / "agent_workspace/exports/report.txt")])[0].name == "report.txt"
    with pytest.raises(email_service.EmailConfigError, match="agent_workspace/exports"):
        email_service._attachment_paths([str(email_env / "secret.txt")])


def test_resend_send_uses_backend_config(email_env, monkeypatch):
    email_service.save_settings(sample_config())
    captured = {}

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"id":"email-1"}'

    def urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["auth"] = request.headers.get("Authorization")
        captured["agent"] = request.get_header("User-agent")
        return Reply()

    monkeypatch.setattr(email_service.urllib.request, "urlopen", urlopen)
    result = email_service.send_email(subject="Report", body="done")
    assert result["status"] == "sent"
    assert result["to"] == ["alice@example.com"]
    assert captured["url"] == "https://api.resend.com/emails"
    assert captured["body"]["from"] == "lab@example.com"
    assert captured["auth"] == "Bearer re_secret"
    # Resend rejects the default Python-urllib agent (403, error code 1010).
    assert captured["agent"] == email_service.USER_AGENT


def test_incomplete_config_can_be_saved_but_not_sent(email_env):
    email_service.save_settings({
        "provider": "resend",
        "recipients": [{"name": "alice", "email": "alice@example.com"}],
        "selectedRecipients": ["alice"],
        "resend": {"from": "", "apiKey": ""},
    })
    assert email_service.public_settings()["configured"] is False
    with pytest.raises(email_service.EmailConfigError, match="resend.apiKey"):
        email_service.send_email(subject="x", body="y")


def test_email_routes_expose_sanitized_settings(email_env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import routes_email

    email_service.save_settings(sample_config())
    app = FastAPI()
    app.include_router(routes_email.router)
    http = TestClient(app)
    settings = http.get("/api/email/settings")
    assert settings.status_code == 200
    assert settings.json()["resend"]["apiKeyConfigured"] is True
    assert "re_secret" not in settings.text
    updated = http.put("/api/email/settings", json={
        "recipients": [{"name": "new", "email": "new@example.com"}],
        "selectedRecipients": ["new"],
    })
    assert updated.status_code == 200
    assert updated.json()["selectedRecipients"] == ["new"]
    denied = http.post("/api/email/send", json={
        "subject": "x", "body": "y", "attachments": ["config.local.json"],
    })
    assert denied.status_code == 422
    assert "agent_workspace/exports" in denied.json()["detail"]


def test_webhook_provider_sends_json_without_attachments(email_env, monkeypatch):
    email_service.save_settings({
        **sample_config(),
        "provider": "webhook",
        "webhook": {"url": "https://hooks.example.test/mail", "token": "hook-token"},
    })
    captured = {}

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"ok":true}'

    def urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["auth"] = request.get_header("Authorization")
        return Reply()

    monkeypatch.setattr(email_service.urllib.request, "urlopen", urlopen)
    result = email_service.send_email(subject="Report", body="done")
    assert result["provider"] == "webhook"
    assert captured["url"] == "https://hooks.example.test/mail"
    assert captured["body"]["token"] == "hook-token"
    assert captured["auth"] == "Bearer hook-token"
    assert captured["body"]["to"] == ["alice@example.com"]


def test_multiple_selected_recipients_are_all_used(email_env):
    email_service.save_settings({
        **sample_config(),
        "recipients": [
            {"name": "alice", "email": "alice@example.com"},
            {"name": "bob", "email": "bob@example.com"},
        ],
        "selectedRecipients": ["alice", "bob"],
    })
    cfg = email_service._load()
    assert email_service.resolve_recipients(cfg) == ["alice@example.com", "bob@example.com"]
    assert email_service.resolve_recipients(cfg, "alice") == ["alice@example.com"]


class FakeSMTP:
    """Records the SMTP conversation; the class attributes steer it."""
    starttls_offered = True
    instances: list = []

    def __init__(self, host, port, **kwargs):
        self.host, self.port, self.calls, self.sent = host, port, [], None
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def ehlo(self):
        self.calls.append("ehlo")

    def has_extn(self, name):
        return name == "starttls" and self.starttls_offered

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(f"login:{user}")

    def send_message(self, message):
        self.sent = message


@pytest.fixture
def fake_smtp(monkeypatch):
    FakeSMTP.instances = []
    FakeSMTP.starttls_offered = True
    monkeypatch.setattr(email_service.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(email_service.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


def smtp_settings(**smtp):
    base = {"host": "smtp.example.test", "port": 587, "secure": False,
            "user": "lab@example.com", "pass": "pw", "from": "lab@example.com"}
    return {**sample_config(), "provider": "smtp", "smtp": {**base, **smtp}}


def test_smtp_starttls_login_and_typed_attachments(email_env, fake_smtp):
    email_service.save_settings(smtp_settings())
    exports = email_env / "agent_workspace" / "exports"
    exports.mkdir(parents=True)
    (exports / "run.csv").write_text("t,temp\n0,25\n", encoding="utf-8")
    result = email_service.send_email(subject="Run", body="data", attachments=[str(exports / "run.csv")])
    client = fake_smtp.instances[0]
    assert result["provider"] == "smtp" and result["login"] is True
    assert client.calls == ["ehlo", "starttls", "ehlo", "login:lab@example.com"]
    parts = [part for part in client.sent.iter_attachments()]
    assert parts[0].get_content_type() == "text/csv"


def test_smtp_relay_without_login_may_skip_tls(email_env, fake_smtp):
    fake_smtp.starttls_offered = False
    email_service.save_settings(smtp_settings(user="", **{"pass": ""}))
    email_service.send_email(subject="Run", body="data")
    assert fake_smtp.instances[0].calls == ["ehlo"]
    assert fake_smtp.instances[0].sent is not None


def test_smtp_refuses_password_without_tls(email_env, fake_smtp):
    fake_smtp.starttls_offered = False
    email_service.save_settings(smtp_settings())
    with pytest.raises(email_service.EmailSendError, match="unencrypted"):
        email_service.send_email(subject="Run", body="data")
    assert fake_smtp.instances[0].sent is None


def test_smtp_user_and_password_go_together(email_env, fake_smtp):
    email_service.save_settings(smtp_settings(**{"pass": ""}))
    with pytest.raises(email_service.EmailConfigError, match="go together"):
        email_service.send_email(subject="Run", body="data")


def test_smtp_login_rejection_is_explained(email_env, monkeypatch, fake_smtp):
    def reject(self, user, password):
        raise email_service.smtplib.SMTPAuthenticationError(535, b"bad credentials")
    monkeypatch.setattr(FakeSMTP, "login", reject)
    email_service.save_settings(smtp_settings())
    with pytest.raises(email_service.EmailSendError, match="app password"):
        email_service.send_email(subject="Run", body="data")


def test_webhook_get_template_carries_token_and_fits_the_url(email_env, monkeypatch):
    email_service.save_settings({
        **sample_config(), "provider": "webhook",
        "webhook": {"url": "https://push.example.test/{token}/{title}/{body}", "token": "k1"},
    })
    captured = {}

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b"ok"

    def urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["auth"] = request.get_header("Authorization")
        return Reply()

    monkeypatch.setattr(email_service.urllib.request, "urlopen", urlopen)
    email_service.send_email(subject="Report", body="x" * 5000)
    assert captured["method"] == "GET"
    assert captured["url"].startswith("https://push.example.test/k1/Report/")
    assert len(captured["url"]) <= email_service.WEBHOOK_URL_LIMIT
    assert captured["url"].endswith("%E2%80%A6")  # body shortened with an ellipsis
    assert captured["auth"] == "Bearer k1"
