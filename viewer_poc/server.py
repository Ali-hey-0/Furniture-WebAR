"""Threaded static HTTP server for the isolated Three.js viewer."""

import argparse
import functools
import logging
import mimetypes
import signal
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import FrameType
from typing import Optional


LOGGER = logging.getLogger(__name__)


def register_web_mime_types() -> None:
    """Register deterministic MIME types needed by WebGL asset loaders."""

    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/javascript", ".mjs")
    mimetypes.add_type("application/wasm", ".wasm")
    mimetypes.add_type("model/gltf-binary", ".glb")
    mimetypes.add_type("model/gltf+json", ".gltf")
    mimetypes.add_type("image/ktx2", ".ktx2")
    mimetypes.add_type("image/avif", ".avif")
    mimetypes.add_type("image/webp", ".webp")


class ViewerRequestHandler(SimpleHTTPRequestHandler):
    """Static handler with structured access logging."""

    server_version = "ViewerPoC/1.0"

    def log_message(self, format_string: str, *args: object) -> None:
        LOGGER.info(
            "HTTP request served",
            extra={
                "event": "viewer_http_request",
                "client_address": self.client_address[0],
                "request_message": format_string % args,
            },
        )


class ViewerHTTPServer(ThreadingHTTPServer):
    """Threaded server configured for quick shutdown and test reuse."""

    allow_reuse_address = True
    daemon_threads = True


class ViewerServer:
    """Lifecycle-managed background server for ``viewer_poc`` static files."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8080,
        directory: Optional[Path] = None,
    ) -> None:
        if not isinstance(host, str) or not host.strip():
            raise ValueError("host must be a non-empty string")
        if isinstance(port, bool) or not isinstance(port, int):
            raise ValueError("port must be an integer")
        if port < 0 or port > 65535:
            raise ValueError("port must be between 0 and 65535")

        serve_directory = (
            Path(directory).resolve()
            if directory is not None
            else Path(__file__).resolve().parent
        )
        if not serve_directory.is_dir():
            raise ValueError(
                "serve directory does not exist: {0}".format(serve_directory)
            )

        register_web_mime_types()
        handler_factory = functools.partial(
            ViewerRequestHandler, directory=str(serve_directory)
        )
        self.host = host.strip()
        self.directory = serve_directory
        self._httpd = ViewerHTTPServer((self.host, port), handler_factory)
        self.port = int(self._httpd.server_address[1])
        self._thread = None  # type: Optional[threading.Thread]
        self._closed = False

    @property
    def base_url(self) -> str:
        return "http://{0}:{1}".format(self.host, self.port)

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> "ViewerServer":
        if self._closed:
            raise RuntimeError("server cannot be restarted after it has been closed")
        if self.is_running:
            return self
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="viewer-poc-http",
            daemon=True,
        )
        self._thread.start()
        LOGGER.info(
            "Viewer server started",
            extra={
                "event": "viewer_server_started",
                "base_url": self.base_url,
                "directory": str(self.directory),
            },
        )
        return self

    def stop(self) -> None:
        if self._closed:
            return
        if self.is_running:
            self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            if self._thread.is_alive():
                raise RuntimeError("viewer server thread did not stop cleanly")
        self._closed = True
        LOGGER.info(
            "Viewer server stopped",
            extra={
                "event": "viewer_server_stopped",
                "base_url": self.base_url,
            },
        )

    def __enter__(self) -> "ViewerServer":
        return self.start()

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        self.stop()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Serve the isolated Three.js WebGL viewer."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument(
        "--directory",
        type=Path,
        default=None,
        help="Static root (defaults to the viewer_poc directory).",
    )
    arguments = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    shutdown_requested = threading.Event()

    def request_shutdown(
        signum: int, frame: Optional[FrameType]
    ) -> None:
        del frame
        LOGGER.info(
            "Viewer server shutdown requested",
            extra={
                "event": "viewer_server_shutdown_requested",
                "signal": signum,
            },
        )
        shutdown_requested.set()

    previous_sigint = signal.signal(signal.SIGINT, request_shutdown)
    previous_sigterm = signal.signal(signal.SIGTERM, request_shutdown)
    server = ViewerServer(
        host=arguments.host,
        port=arguments.port,
        directory=arguments.directory,
    )
    try:
        server.start()
        LOGGER.info(
            "Viewer available",
            extra={
                "event": "viewer_server_ready",
                "url": "{0}/index.html".format(server.base_url),
            },
        )
        while not shutdown_requested.wait(timeout=0.5):
            if not server.is_running:
                raise RuntimeError("viewer server thread exited unexpectedly")
    except KeyboardInterrupt:
        shutdown_requested.set()
    finally:
        server.stop()
        signal.signal(signal.SIGINT, previous_sigint)
        signal.signal(signal.SIGTERM, previous_sigterm)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
