"""Sessions to ManGO that survive network drops."""

import os
import socket
import ssl
import time

from irods.exception import CollectionDoesNotExist, DataObjectDoesNotExist, NetworkException
from irods.session import iRODSSession

_NETWORK = (NetworkException, socket.gaierror, socket.timeout, ConnectionError,
            TimeoutError, ssl.SSLError)
_AUTH = {"CAT_INVALID_AUTHENTICATION", "CAT_PASSWORD_EXPIRED", "CAT_INVALID_USER",
         "PAM_AUTH_PASSWORD_FAILED", "AUTH_FILE_DOES_NOT_EXIST", "NO_PASSWORD_ENTERED"}
CHECKSUM_TIMEOUT = 6 * 3600     # the server is silent while it checksums a huge file


class LoginRequired(Exception):
    """No valid ManGO login on this PC (never logged in, or it expired)."""


class OutageTooLong(Exception):
    """The network stayed away longer than the user wants to wait."""


def _chain(exc):
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def is_auth_error(exc):
    return any(isinstance(e, LoginRequired) or type(e).__name__ in _AUTH
               for e in _chain(exc))


def is_network_error(exc):
    """True for a dropped link, also when the client wrapped it in another error."""
    if isinstance(exc, OutageTooLong) or is_auth_error(exc):
        return False
    # a certificate failure is a configuration problem, not a drop
    if any(isinstance(e, ssl.SSLCertVerificationError) for e in _chain(exc)):
        return False
    return any(isinstance(e, _NETWORK) for e in _chain(exc))


def env_file():
    return os.environ.get("IRODS_ENVIRONMENT_FILE",
                          os.path.expanduser("~/.irods/irods_environment.json"))


def forbid_interactive_login():
    """Make an expired login raise LoginRequired. Without this the client would
    wait for a browser or keyboard answer nobody can see."""
    from irods.auth import pam_interactive as pi

    def refuse(self, request):
        raise LoginRequired("the ManGO login has expired")
    pi._pam_interactive_ClientAuthState.pam_auth_client_request = refuse


def enable_keepalive():
    """Let Windows probe idle lines every 30 s, so a dead line is noticed even
    while the server is silent (checksumming a large file)."""
    from irods.connection import Connection as IrodsConnection
    if getattr(IrodsConnection, "_mango_keepalive", False):
        return
    original = IrodsConnection._connect

    def connect(self):
        result = original(self)
        try:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            if hasattr(socket, "SIO_KEEPALIVE_VALS"):
                self.socket.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 30000, 5000))
        except (OSError, AttributeError, ValueError):
            pass        # only an improvement; never a reason to fail
        return result
    IrodsConnection._connect = connect
    IrodsConnection._mango_keepalive = True


def open_session(timeout=30):
    """A session from ~/.irods (or the test server in MANGO_TEST_LOGIN)."""
    enable_keepalive()
    test = os.environ.get("MANGO_TEST_LOGIN")    # host:port:user:password:zone
    if test:
        host, port, user, password, zone = test.split(":")
        import irods.client_configuration as client
        client.data_objects.allow_redirect = False
        s = iRODSSession(host=host, port=int(port), user=user, password=password,
                         zone=zone)
    else:
        if not os.path.exists(env_file()):
            raise LoginRequired("not logged in to ManGO on this PC yet")
        forbid_interactive_login()
        ctx = ssl.create_default_context(purpose=ssl.Purpose.SERVER_AUTH)
        s = iRODSSession(irods_env_file=env_file(), ssl_context=ctx)
    s.connection_timeout = timeout
    return s


class Connection:
    """Runs calls on a session, reconnecting through outages.

    run(fn) calls fn(session). On a network error it waits, reconnects and calls
    fn again, until `patience` seconds without a successful call have passed.
    on_wait(seconds_left) is called before each wait.
    """

    def __init__(self, patience=1800, wait=10, timeout=30, opener=None, on_wait=None):
        self.patience, self.wait, self.timeout = patience, wait, timeout
        self.opener = opener or open_session
        self.on_wait = on_wait or (lambda left: None)
        self._session = None
        self._down_since = None

    @property
    def session(self):
        if self._session is None:
            self._session = self.opener(self.timeout)
        return self._session

    def drop(self):
        s, self._session = self._session, None
        if s is not None:
            try:
                s.cleanup()
            except Exception:  # noqa: BLE001 -- already broken
                pass

    close = drop

    def ok(self):
        self._down_since = None

    def wait_out(self, exc):
        """Called after a network error: wait once, or raise OutageTooLong."""
        now = time.monotonic()
        if self._down_since is None:
            self._down_since = now
        left = self.patience - (now - self._down_since)
        if left <= 0:
            raise OutageTooLong(
                f"no connection to ManGO for {self.patience / 60:.0f} minutes") from exc
        self.on_wait(left)
        self.drop()
        time.sleep(min(self.wait, left))

    def run(self, fn):
        while True:
            try:
                result = fn(self.session)
                self.ok()
                return result
            except Exception as exc:
                if not is_network_error(exc):
                    raise
                self.wait_out(exc)

    # --- small helpers used everywhere ------------------------------------
    def stat(self, path):
        """Data object (with .replicas), or None."""
        def op(s):
            try:
                return s.data_objects.get(path)
            except (DataObjectDoesNotExist, CollectionDoesNotExist):
                return None
        return self.run(op)

    def collection_exists(self, path):
        def op(s):
            try:
                s.collections.get(path)
                return True
            except CollectionDoesNotExist:
                return False
        return self.run(op)

    def make_collection(self, path):
        self.run(lambda s: s.collections.create(path))

    def list_collections(self, path):
        return self.run(lambda s: sorted(
            c.name for c in s.collections.get(path).subcollections))
