"""Buttondown draft operations. No delivery, scheduling or deletion routes."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

from dotenv import dotenv_values
import requests

if __package__:
    from .newsletter import NewsletterError, atomic_text, digest, reviewed, site_settings, workspace_text
else:
    from newsletter import NewsletterError, atomic_text, digest, reviewed, site_settings, workspace_text


ORIGIN = "https://api.buttondown.com"
EMAILS = "/v1/emails"
VERSION = "2026-04-01"
KEY = "BUTTONDOWN_DRAFT_API_KEY"
APPROVAL = "SAVE DRAFT"
EMAIL_ID = re.compile(r"em_[A-Za-z0-9]{1,100}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
SHA = re.compile(r"[0-9a-f]{64}")


def credential(root):
    key = os.environ.get(KEY)
    if key is None:
        key = dotenv_values(root / ".env", interpolate=False).get(KEY)
    if not key or not all("!" <= c <= "~" for c in key):
        raise NewsletterError(f"Set {KEY} to the verified restricted newsletter key.")
    return key


def is_id(value):
    return isinstance(value, str) and EMAIL_ID.fullmatch(value) is not None


class DraftClient:
    def __init__(self, session, key):
        self.session = session
        self.session.trust_env = False
        self.session.headers.update({"Authorization": f"Token {key}", "X-API-Version": VERSION})

    def _request(self, method, path, expected, **kwargs):
        # Only fixed paths or a validated email ID can reach this transport.
        try:
            response = self.session.request(method, ORIGIN + path, timeout=10,
                                            allow_redirects=False, **kwargs)
            if method == "GET" and path.startswith(EMAILS + "/") and response.status_code == 404:
                raise NewsletterError("Buttondown GET returned HTTP 404 for the mapped email. Verify the account and draft in the UI; the CLI will not recreate it.")
            if response.status_code != expected:
                raise NewsletterError(f"Buttondown {method} returned HTTP {response.status_code}.")
            data = response.json()
        except (requests.RequestException, ValueError) as error:
            if isinstance(error, NewsletterError):
                raise
            raise NewsletterError(f"Buttondown {method} failed or returned unreadable JSON.") from None
        if not isinstance(data, dict):
            raise NewsletterError(f"Buttondown {method} returned an invalid object.")
        return data

    def get(self, email_id):
        if not is_id(email_id):
            raise NewsletterError("Invalid Buttondown email ID.")
        return self._request("GET", f"{EMAILS}/{email_id}", 200)

    def create(self, content, marker):
        return self._request("POST", EMAILS, 201, json={
            "subject": content["subject"], "body": content["body"],
            "status": "draft", "metadata": marker,
        })

    def update(self, email_id, content):
        if not is_id(email_id):
            raise NewsletterError("Invalid Buttondown email ID.")
        return self._request("PATCH", f"{EMAILS}/{email_id}", 200, json={
            "subject": content["subject"], "body": content["body"],
        })

    def matches(self, marker):
        # Never follow a provider-supplied URL with our credential. An unfiltered
        # list detects matching issues that have left draft status as well.
        found = []
        for page in range(1, 201):
            data = self._request("GET", EMAILS, 200, params={"page": page})
            rows = data.get("results")
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise NewsletterError("Invalid Buttondown email list; recovery stopped.")
            found.extend(row for row in rows if owned(row, marker))
            if "next" not in data or (data["next"] is not None and not isinstance(data["next"], str)):
                raise NewsletterError("Invalid Buttondown pagination; recovery stopped.")
            if data["next"] is None:
                return found
        raise NewsletterError("Email lookup exceeded the page limit; recovery stopped.")


def owned(email, marker):
    metadata = email.get("metadata")
    return isinstance(metadata, dict) and all(metadata.get(k) == v for k, v in marker.items())


def verify(email, account, marker, expected_id=None):
    email_id = email.get("id")
    url = email.get("absolute_url")
    revision = email.get("modification_date")
    try:
        parts = urlsplit(url) if isinstance(url, str) else urlsplit("")
    except ValueError:
        raise NewsletterError("Buttondown response has an invalid newsletter URL.") from None
    # For v1 require the standard Buttondown archive URL, not an unverified
    # custom domain. The operator verifies the newsletter/key before the write.
    if (parts.scheme != "https" or parts.netloc not in {"buttondown.com", "buttondown.email"}
            or not parts.path.startswith(f"/{account}/archive/")):
        raise NewsletterError("Buttondown response did not identify the expected newsletter.")
    if (not is_id(email_id) or (expected_id is not None and email_id != expected_id)
            or not owned(email, marker)):
        raise NewsletterError("Buttondown response did not identify the expected owned email.")
    if email.get("status") != "draft":
        raise NewsletterError("The owned Buttondown email is not a draft; stop and inspect it in the UI.")
    if not isinstance(revision, str) or not revision.strip() or len(revision) > 80:
        raise NewsletterError("Buttondown did not return a usable draft revision.")
    return {"id": email_id, "revision": revision}


@contextmanager
def locked(folder):
    fd = os.open(folder / ".save-lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise NewsletterError("Another draft operation is running for this issue.") from None
        yield
    finally:
        os.close(fd)


def content_hash(content):
    return digest(json.dumps([content.get("subject"), content.get("body")], ensure_ascii=False))


def state_load(path, account, marker):
    if not path.exists() and not path.is_symlink():
        return {"version": 1, "account": account, "marker": marker, "synced": None, "pending": None}
    try:
        state = json.loads(workspace_text(path))
        synced, pending = state["synced"], state["pending"]
        if (state["version"] != 1 or state["account"] != account or state["marker"] != marker
                or (synced is not None and (
                    not is_id(synced["id"]) or not isinstance(synced["revision"], str)
                    or not SHA.fullmatch(synced["digest"])))
                or (pending is not None and not SHA.fullmatch(pending))
                or type(state.get("recheck_create", False)) is not bool
                or (state.get("recheck_create", False) and synced is not None)):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise NewsletterError("Invalid or mismatched draft state. Preserve it and inspect the dashboard.") from None
    return state


def record(path, state, *, synced, pending):
    atomic_text(path, json.dumps({**state, "recheck_create": bool(state.get("recheck_create") and synced is None),
                                       "synced": synced, "pending": pending}, indent=2) + "\n")


def recover(client, path, state, account, marker, *, confirm_not_created):
    pending = state["pending"]
    synced = state["synced"]
    if pending is None:
        raise NewsletterError("There is no uncertain write to reconcile.")
    if confirm_not_created:
        if synced:
            raise NewsletterError("Not-created confirmation is only for an uncertain first create.")
        if not sys.stdin.isatty():
            raise NewsletterError("Not-created resolution requires interactive confirmation.")
        print(f"Confirm in Buttondown that the key belongs to {account}, the original request is no longer "
              "in flight, and no matching email exists in any status. If unsure, stop.")
        try:
            accepted = input("Type NOT CREATED to confirm: ")
        except (EOFError, KeyboardInterrupt):
            accepted = ""
        if accepted != "NOT CREATED":
            raise NewsletterError("Cancelled; pending state was kept.")
    if synced:
        email = client.get(synced["id"])
    else:
        rows = client.matches(marker)
        if not rows:
            if not confirm_not_created:
                raise NewsletterError("No match is not proof of absence. Keep pending state unless absence can be independently verified; see --reconcile --confirm-not-created.")
            record(path, {**state, "recheck_create": True}, synced=None, pending=None)
            print("Pending create cleared locally. No remote write. A separate save will look up the marker again before creating.")
            return
        if len(rows) != 1:
            raise NewsletterError("Recovery found conflicting matches. Inspect Buttondown; no write was made.")
        if confirm_not_created:
            raise NewsletterError("A matching email exists. Keep pending state and use --reconcile without --confirm-not-created.")
        # Retrieve the candidate directly to verify its current status and revision.
        email = client.get(rows[0].get("id"))
        if email.get("id") != rows[0].get("id"):
            raise NewsletterError("Recovery returned a different email ID.")
    verified = verify(email, account, marker, synced["id"] if synced else None)
    if content_hash(email) != pending:
        raise NewsletterError("Cannot prove the pending content was saved. Keep local state and inspect the draft in Buttondown.")
    record(path, state, synced={**verified, "digest": pending}, pending=None)
    print(f"Reconciled Buttondown draft {verified['id']}; no remote write.")


def confirm(account, rendered):
    if not sys.stdin.isatty():
        raise NewsletterError("Draft writes require interactive confirmation.")
    print(f"Buttondown account: {account}\nSource: {rendered.source['kind']}:{rendered.source['slug']}"
          f"\nSubject: {rendered.subject}")
    print("Confirm separate approval for this write, that the excerpt may leave this machine, "
          "and that you verified the restricted key, account and API version in Buttondown. "
          "Do not edit or send this draft in Buttondown while saving.")
    try:
        accepted = input(f"Type {APPROVAL} to continue: ")
    except (EOFError, KeyboardInterrupt):
        raise NewsletterError("Cancelled; no write was made.") from None
    if accepted != APPROVAL:
        raise NewsletterError("Cancelled; no write was made.")


def save_draft(root, folder, *, reconcile, confirm_not_created=False):
    _, account = site_settings(root)
    # Pin ownership to the newsletter and issue slug, independently of draft promotion.
    marker = {"abm_tool": "newsletter-v1", "abm_source": digest(f"{account}:{folder.name}")}
    path = folder / ".buttondown.json"
    with locked(folder):
        state = state_load(path, account, marker)
        if state["pending"] and not reconcile:
            raise NewsletterError("The last write may have succeeded. Inspect Buttondown and use --reconcile; do not retry.")
        if reconcile:
            if not state["pending"]:
                raise NewsletterError("There is no uncertain write to reconcile.")
            if confirm_not_created and (state["synced"] or not sys.stdin.isatty()):
                raise NewsletterError("Not-created resolution requires an interactive pending first create.")
            with requests.Session() as session:
                recover(DraftClient(session, credential(root)), path, state, account, marker,
                        confirm_not_created=confirm_not_created)
            return
        rendered = reviewed(root, folder)
        content = {"subject": rendered.subject, "body": rendered.fragment}
        requested = content_hash(content)
        confirm(account, rendered)
        # Do not send stale material if the issue changed while confirmation was open.
        if reviewed(root, folder) != rendered:
            raise NewsletterError("Issue changed during confirmation. Review the new preview before saving.")
        with requests.Session() as session:
            client = DraftClient(session, credential(root))
            synced = state["synced"]
            if synced:
                remote = verify(client.get(synced["id"]), account, marker, synced["id"])
                if remote["revision"] != synced["revision"]:
                    raise NewsletterError("The draft changed in Buttondown; inspect it before updating.")
                if requested == synced["digest"]:
                    print(f"Buttondown draft {remote['id']} is unchanged.")
                    return
            elif state.get("recheck_create") and client.matches(marker):
                raise NewsletterError("A matching email appeared after reconciliation. Stop and inspect Buttondown; no new draft was created.")
            record(path, state, synced=synced, pending=requested)
            try:
                email = client.update(synced["id"], content) if synced else client.create(content, marker)
                verified = verify(email, account, marker, synced["id"] if synced else None)
                record(path, state, synced={**verified, "digest": requested}, pending=None)
            except (NewsletterError, OSError) as error:
                detail = str(error) if isinstance(error, NewsletterError) else "Could not persist verified draft state."
                raise NewsletterError(
                    f"{detail} The write may have succeeded; inspect Buttondown and use --reconcile. Do not retry."
                ) from None
            print(f"Saved Buttondown draft {verified['id']}. No delivery requested.")
