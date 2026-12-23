"""Explicit mail credential stores with no silent plaintext fallback."""
from __future__ import annotations

import json
import os
import re
import stat
import tempfile
import threading
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from .providers import MailError


_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}\Z")
_FIELDS = frozenset({"access_token", "refresh_token", "client_id", "client_secret", "password"})
_SAFE_KEYRING_MODULES = frozenset({
    "keyring.backends.Windows",
    "keyring.backends.macOS",
    "keyring.backends.SecretService",
    "keyring.backends.kwallet",
})


def _validate_part(value: str, label: str) -> str:
    if not isinstance(value, str) or not _PART.fullmatch(value):
        raise MailError(f"Invalid {label} in mail credential reference")
    return value


class CredentialVault:
    """Resolve explicit keyring/file references; environment credentials remain legacy."""

    def __init__(self, file_path: Path, namespace: str = "local-desktop") -> None:
        self.file_path = Path(file_path).expanduser()
        self.namespace = _validate_part(namespace, "deployment namespace")
        self._lock = threading.RLock()

    @staticmethod
    def _keyring_api():
        try:
            import keyring
        except ImportError as exc:  # pragma: no cover - depends on installation
            raise MailError("OS credential store support is not installed; install keyring") from exc
        try:
            backend = keyring.get_keyring()
        except Exception as exc:
            raise MailError("OS credential store is unavailable") from exc
        module = backend.__class__.__module__
        if module not in _SAFE_KEYRING_MODULES:
            raise MailError("No supported OS credential store is available; refusing an insecure keyring backend")
        return keyring, backend

    def keyring_status(self) -> dict[str, str | bool]:
        try:
            _, backend = self._keyring_api()
        except MailError as exc:
            return {"available": False, "backend": "unavailable", "reason": str(exc)}
        return {"available": True, "backend": backend.__class__.__module__ + "." + backend.__class__.__name__}

    def reference(self, backend: str, account: str, generation: str, field: str) -> str:
        if backend not in {"keyring", "file"}:
            raise MailError("Credential store must be keyring or file")
        account = _validate_part(account, "account")
        generation = _validate_part(generation, "credential generation")
        if field not in _FIELDS:
            raise MailError("Unsupported mail credential field")
        return f"{backend}://{quote(self.namespace, safe='')}/{quote(account, safe='')}/{quote(generation, safe='')}/{quote(field, safe='')}"

    def _parts(self, reference: str) -> tuple[str, str, str, str, str]:
        if not isinstance(reference, str) or len(reference) > 512:
            raise MailError("Invalid mail credential reference")
        parsed = urlsplit(reference)
        backend = parsed.scheme
        namespace = unquote(parsed.netloc)
        parts = [unquote(part) for part in parsed.path.strip("/").split("/")]
        if backend not in {"keyring", "file"} or len(parts) != 3 or parsed.query or parsed.fragment:
            raise MailError("Invalid mail credential reference")
        account, generation, field = parts
        _validate_part(namespace, "deployment namespace")
        _validate_part(account, "account")
        _validate_part(generation, "credential generation")
        if field not in _FIELDS:
            raise MailError("Unsupported mail credential field")
        return backend, namespace, account, generation, field

    @staticmethod
    def _service(namespace: str, account: str, generation: str) -> str:
        return f"vestigia-mcp/mailroom/{namespace}/{account}/{generation}"

    def _read_file(self) -> dict[str, str]:
        try:
            if self.file_path.is_symlink() or self.file_path.parent.is_symlink():
                raise MailError("Mail credential path cannot use symlinks")
            metadata = self.file_path.lstat()
            if os.name != "nt":
                parent_metadata = self.file_path.parent.stat()
                if (metadata.st_uid != os.getuid() or metadata.st_mode & 0o077
                        or parent_metadata.st_uid != os.getuid() or parent_metadata.st_mode & 0o077):
                    raise MailError("Mail credential file or parent directory permissions are too broad")
                if not stat.S_ISREG(metadata.st_mode):
                    raise MailError("Mail credential path must be a regular file")
            if metadata.st_size > 4_000_000:
                raise MailError("Mail credential file exceeds the 4 MB limit")
            raw = self.file_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except MailError:
            raise
        except OSError as exc:
            raise MailError("Unable to read the explicitly selected mail credential file") from exc
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MailError("Mail credential file is not valid JSON") from exc
        if not isinstance(value, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in value.items()):
            raise MailError("Mail credential file has an invalid structure")
        return value

    def _write_file(self, values: dict[str, str]) -> None:
        parent = self.file_path.parent
        try:
            parent_existed = parent.exists()
            if parent.is_symlink():
                raise MailError("Mail credential directory cannot be a symlink")
            parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if os.name != "nt":
                parent_metadata = parent.stat()
                if parent_metadata.st_uid != os.getuid():
                    raise MailError("Mail credential directory must be owned by the current OS user")
                if parent_existed and parent_metadata.st_mode & 0o077:
                    raise MailError("Mail credential directory permissions are too broad")
                if not parent_existed:
                    parent.chmod(0o700)
            fd, temporary = tempfile.mkstemp(prefix=".mail-credentials-", dir=parent)
            try:
                if os.name != "nt":
                    os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(values, stream, sort_keys=True)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.file_path)
                if os.name != "nt":
                    self.file_path.chmod(0o600)
            finally:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
        except MailError:
            raise
        except OSError as exc:
            raise MailError("Unable to safely write the explicitly selected mail credential file") from exc

    def put(self, backend: str, account: str, generation: str, field: str, value: str) -> str:
        if not isinstance(value, str) or not value:
            raise MailError("Mail credential cannot be empty")
        reference = self.reference(backend, account, generation, field)
        store, namespace, account, generation, field = self._parts(reference)
        with self._lock:
            if store == "keyring":
                keyring, _ = self._keyring_api()
                try:
                    keyring.set_password(self._service(namespace, account, generation), field, value)
                except Exception as exc:
                    raise MailError("Unable to store credential in the OS credential store") from exc
            else:
                values = self._read_file()
                values[reference] = value
                self._write_file(values)
        return reference

    def get(self, reference: str) -> str:
        backend, namespace, account, generation, field = self._parts(reference)
        with self._lock:
            if backend == "keyring":
                keyring, _ = self._keyring_api()
                try:
                    value = keyring.get_password(self._service(namespace, account, generation), field)
                except Exception as exc:
                    raise MailError("Unable to read credential from the OS credential store") from exc
            else:
                value = self._read_file().get(reference)
        if not isinstance(value, str) or not value:
            raise MailError("Configured mail credential is unavailable")
        return value

    def exists(self, reference: str) -> bool:
        try:
            self.get(reference)
            return True
        except MailError:
            return False

    def delete(self, reference: str) -> None:
        backend, namespace, account, generation, field = self._parts(reference)
        with self._lock:
            if backend == "keyring":
                keyring, _ = self._keyring_api()
                try:
                    keyring.delete_password(self._service(namespace, account, generation), field)
                except Exception as exc:
                    # An absent item and an unavailable keyring are distinguishable only by
                    # reading first; avoid propagating backend messages that can contain data.
                    try:
                        if keyring.get_password(self._service(namespace, account, generation), field) is None:
                            return
                    except Exception:
                        pass
                    raise MailError("Unable to delete a mail credential from the OS credential store") from exc
            else:
                values = self._read_file()
                if reference in values:
                    values.pop(reference)
                    self._write_file(values)

