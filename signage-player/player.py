#!/usr/bin/env python3
"""TAKT Signage Player for a dedicated desktop/kiosk account."""
import argparse
import getpass
import json
import sys
import time
from pathlib import Path

from player_config import Pairing, default_path, load, save

VERSION = "0.1.0"


def main():
    parser = argparse.ArgumentParser(description="TAKT Signage Player")
    parser.add_argument("--config", type=Path, default=default_path())
    parser.add_argument("--pair", action="store_true", help="Gerät mit einem neuen Schlüssel koppeln")
    parser.add_argument("--windowed", action="store_true", help="Testbetrieb im Fenster")
    parser.add_argument("--screen", type=int, default=0, help="Bildschirmindex (0 = erster Bildschirm)")
    args = parser.parse_args()
    try:
        if args.pair:
            pairing = Pairing(input("TAKT HTTPS-Adresse: "), int(input("Gerät-ID: ")),
                              getpass.getpass("Geräteschlüssel (Bearer): ").strip())
            save(args.config, pairing)
            print("Kopplung lokal gespeichert. Beim Start wird die Verbindung geprüft.")
            return 0
        pairing = load(args.config)
    except (OSError, ValueError, TypeError, KeyError) as error:
        print("Kopplung fehlt oder ist ungültig. Bitte --pair verwenden.", file=sys.stderr)
        return 2
    try:
        from PySide6.QtCore import QByteArray, QTimer, QUrl, Qt
        from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
        from PySide6.QtWidgets import QApplication, QLabel, QStackedLayout, QWidget
        from PySide6.QtWebEngineCore import (QWebEnginePage, QWebEngineProfile,
                                             QWebEngineSettings, QWebEngineUrlRequestInterceptor)
        from PySide6.QtWebEngineWidgets import QWebEngineView
    except ImportError:
        print("Qt WebEngine fehlt. Bitte die Player-Abhängigkeiten installieren.", file=sys.stderr)
        return 3

    class Interceptor(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, info):
            kind = pairing.request_kind(info.requestUrl().toString())
            if kind is None or bytes(info.requestMethod()) != b"GET":
                info.block(True)
            elif kind == "display":
                info.setHttpHeader(QByteArray(b"Authorization"),
                                   QByteArray(("Bearer " + pairing.token).encode("ascii")))

    class Page(QWebEnginePage):
        def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
            return bool(is_main_frame and pairing.request_kind(url.toString()) == "display")

        def createWindow(self, _kind):
            return None

    app = QApplication(sys.argv[:1])
    app.setApplicationName("TAKT Signage Player")
    displays = app.screens()
    if not 0 <= args.screen < len(displays):
        print("Ungültiger Bildschirmindex.", file=sys.stderr)
        return 2
    screen = displays[args.screen]

    class Player(QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("TAKT Signage Player")
            self.setStyleSheet("background:#142b42;color:#fff")
            self.stack = QStackedLayout(self)
            self.notice = QLabel("TAKT Signage\n\nVerbindung wird geprüft …")
            self.notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.notice.setWordWrap(True)
            self.notice.setStyleSheet("font-size:26px;padding:32px;")
            self.stack.addWidget(self.notice)
            self.profile = QWebEngineProfile(self)  # unnamed = off the record
            self.profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.NoCache)
            self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies)
            self.interceptor = Interceptor(self.profile)
            self.profile.setUrlRequestInterceptor(self.interceptor)
            self.page = Page(self.profile, self)
            settings = self.page.settings()
            for attribute in ("LocalContentCanAccessRemoteUrls", "LocalContentCanAccessFileUrls",
                              "JavascriptCanOpenWindows", "PluginsEnabled", "FullScreenSupportEnabled"):
                settings.setAttribute(getattr(QWebEngineSettings.WebAttribute, attribute), False)
            self.page.featurePermissionRequested.connect(
                lambda origin, feature: self.page.setFeaturePermission(
                    origin, feature, QWebEnginePage.PermissionPolicy.PermissionDeniedByUser))
            self.profile.downloadRequested.connect(lambda download: download.cancel())
            self.view = QWebEngineView(self)
            self.view.setPage(self.page)
            self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
            self.stack.addWidget(self.view)
            self.net = QNetworkAccessManager(self)
            self.reply = None
            self.connected_at = None
            self.loaded = False
            self.loading = False
            self.reported_version = None
            self.generation = 0
            self.started_at = 0.0
            self.page.loadStarted.connect(self.on_start)
            self.page.loadFinished.connect(self.on_loaded)
            self.page.renderProcessTerminated.connect(self.on_crash)
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.heartbeat)
            self.timer.start(60000)
            self.guard = QTimer(self)
            self.guard.timeout.connect(self.verify)
            self.guard.start(5000)
            QTimer.singleShot(0, self.heartbeat)

        def mask(self, text="Informationen momentan nicht verfügbar.\nBitte wenden Sie sich an das Personal."):
            self.notice.setText("TAKT Signage\n\n" + text)
            self.stack.setCurrentWidget(self.notice)

        def reload_display(self):
            if not self.loading:
                self.page.load(QUrl(pairing.url("display")))

        def on_start(self):
            self.generation += 1
            self.loading = True
            self.started_at = time.monotonic()
            self.loaded = False
            self.mask("Anzeige wird aktualisiert …")

        def on_loaded(self, ok):
            self.loading = False
            self.loaded = bool(ok)
            if ok:
                self.verify()
            else:
                self.mask()

        def on_crash(self, *_):
            self.generation += 1
            self.loaded = self.loading = False
            self.reported_version = None
            self.mask()
            QTimer.singleShot(3000, self.heartbeat)

        def verify(self):
            if self.loading and time.monotonic() - self.started_at > 25:
                self.page.triggerAction(QWebEnginePage.WebAction.Stop)
                self.loading = self.loaded = False
                self.mask()
            if self.connected_at is None or time.monotonic() - self.connected_at > 80:
                self.mask()
                return
            if self.loading or not self.loaded:
                return
            generation = self.generation
            # Verify only the renderer state; never expose or inject the bearer into JS.
            def checked(valid):
                if generation != self.generation or self.loading:
                    return
                if type(valid) in (int, float) and 0 < valid <= 1_000_000 and self.connected_at is not None and time.monotonic() - self.connected_at <= 80:
                    self.reported_version = int(valid)
                    self.stack.setCurrentWidget(self.view)
                else:
                    self.reported_version = None
                    self.mask()
            self.page.runJavaScript(
                "document.querySelector('.sd-stage') && "
                "document.querySelector('[data-sg-stale]')?.hidden && "
                "Date.now() - Number(document.body.dataset.sgLastVerified) <= 80000 ? "
                "Number(document.body.dataset.sgScreenVersion) : 0", checked)

        def heartbeat(self):
            if self.reply is not None:
                return
            size = screen.size()
            scale = screen.devicePixelRatio()
            payload = {"platform": "windows" if sys.platform == "win32" else "linux" if sys.platform.startswith("linux") else "other",
                       "client_version": VERSION,
                       "screen_width": max(320, min(16384, round(size.width() * scale))),
                       "screen_height": max(320, min(16384, round(size.height() * scale))),
                       "diagnostic_code": "ok" if self.stack.currentWidget() is self.view else "render_error"}
            if self.reported_version is not None:
                payload["reported_screen_version"] = self.reported_version
            request = QNetworkRequest(QUrl(pairing.url("heartbeat")))
            request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
            request.setRawHeader(b"Authorization", ("Bearer " + pairing.token).encode("ascii"))
            request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                                 QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
            request.setTransferTimeout(10000)
            self.reply = self.net.post(request, QByteArray(json.dumps(payload).encode("utf-8")))
            self.reply.finished.connect(self.heartbeat_finished)

        def heartbeat_finished(self):
            reply, self.reply = self.reply, None
            try:
                status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
                if status != 200:
                    raise ValueError("heartbeat")
                result = json.loads(bytes(reply.readAll()))
                version = result.get("version")
                if result.get("ok") is not True or type(version) is not int or version < 1:
                    raise ValueError("invalid heartbeat")
            except (ValueError, TypeError, AttributeError):
                self.connected_at = None
                self.reported_version = None
                self.mask()
                return
            finally:
                reply.deleteLater()
            recovering = self.connected_at is None or self.stack.currentWidget() is self.notice
            self.connected_at = time.monotonic()
            changed = self.reported_version != version
            if recovering or changed or not self.loaded:
                self.reload_display()
            else:
                self.verify()

    player = Player()
    player.setGeometry(screen.geometry())
    if args.windowed:
        player.resize(1280, 720)
        player.show()
    else:
        player.showFullScreen()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
