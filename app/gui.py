"""原生 macOS 視窗（AppKit + WKWebView）。

介面本身沿用 ui/ 的 HTML，由系統內建的 WebKit 繪製——許多 Mac app
都是這樣做的。和「用瀏覽器開」的差別在於：這是真正的 app 視窗，
有自己的 Dock 圖示與選單列，⌘Q 會一併結束背景的伺服器，
而且不會把分頁留在你的瀏覽器裡。

WKWebView 不會自動提供瀏覽器的幾項功能，以下都要自己接：
  - 選單列（沒有 Edit 選單，⌘V 貼不了 API 金鑰）
  - <input type="file">（要自己開 NSOpenPanel）
  - 外部連結（否則會把唯一的視窗導走，且無法返回）
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import objc
from AppKit import (
    NSApp, NSApplication, NSApplicationActivationPolicyRegular, NSBackingStoreBuffered,
    NSClosableWindowMask, NSImage, NSMenu, NSMenuItem, NSMiniaturizableWindowMask,
    NSOpenPanel, NSResizableWindowMask, NSTitledWindowMask, NSWindow, NSWorkspace,
)
from Foundation import NSURL, NSURLRequest, NSObject, NSMakeRect
from WebKit import WKWebView, WKWebViewConfiguration

from app import server as srv

APP_NAME = "文件翻譯器"
MIN_W, MIN_H = 720, 620


class Delegate(NSObject):
    """同時擔任 app、視窗與 WKWebView 的委派。"""

    def initWithURL_(self, url):
        self = objc.super(Delegate, self).init()
        self._url = url
        return self

    # ---- app ----
    def applicationShouldTerminateAfterLastWindowClosed_(self, sender):
        return True

    # ---- WKUIDelegate：檔案選擇 ----
    # 沒有這個方法，<input type="file"> 按下去不會有任何反應。
    def webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(
        self, webview, params, frame, handler
    ):
        panel = NSOpenPanel.openPanel()
        panel.setCanChooseFiles_(True)
        panel.setCanChooseDirectories_(False)
        panel.setAllowsMultipleSelection_(False)
        panel.setAllowedFileTypes_(list(srv.SUPPORTED_EXTS))
        if panel.runModal() == 1:                 # NSModalResponseOK
            handler(panel.URLs())
        else:
            handler(None)                         # 取消也必須回呼一次

    # ---- WKNavigationDelegate：外部連結交給預設瀏覽器 ----
    def webView_decidePolicyForNavigationAction_decisionHandler_(
        self, webview, action, handler
    ):
        url = action.request().URL()
        host = url.host() or ""
        if url.scheme() in ("http", "https") and host not in ("127.0.0.1", "localhost"):
            NSWorkspace.sharedWorkspace().openURL_(url)
            handler(0)                            # cancel
            return
        handler(1)                                # allow


def build_menu():
    """選單列要自己建。少了 Edit 選單，API 金鑰欄位連貼上都做不到。"""
    bar = NSMenu.alloc().init()

    app_item = NSMenuItem.alloc().init()
    bar.addItem_(app_item)
    app_menu = NSMenu.alloc().init()
    app_menu.addItemWithTitle_action_keyEquivalent_(
        f"隱藏 {APP_NAME}", "hide:", "h")
    app_menu.addItem_(NSMenuItem.separatorItem())
    app_menu.addItemWithTitle_action_keyEquivalent_(
        f"結束 {APP_NAME}", "terminate:", "q")
    app_item.setSubmenu_(app_menu)

    edit_item = NSMenuItem.alloc().init()
    bar.addItem_(edit_item)
    edit_menu = NSMenu.alloc().initWithTitle_("編輯")
    for title, sel, key in (
        ("復原", "undo:", "z"), ("重做", "redo:", "Z"),
        (None, None, None),
        ("剪下", "cut:", "x"), ("拷貝", "copy:", "c"),
        ("貼上", "paste:", "v"), ("全選", "selectAll:", "a"),
    ):
        if title is None:
            edit_menu.addItem_(NSMenuItem.separatorItem())
        else:
            edit_menu.addItemWithTitle_action_keyEquivalent_(title, sel, key)
    edit_item.setSubmenu_(edit_menu)

    NSApp.setMainMenu_(bar)


def main():
    import mimetypes
    mimetypes.init()

    # 舊版設定搬到 app 專屬資料夾（只做一次；只在 app 啟動時做，測試不會觸發）
    try:
        if srv.cfgmod.migrate_legacy():
            print("[設定] 已搬到", srv.cfgmod.CONFIG_PATH)
    except OSError as e:
        print("[設定] 搬移失敗，沿用預設值：", e)
    # 快取月清理：啟動時檢查一次，之後 app 開著時每 6 小時再檢查
    srv.start_maintenance()

    httpd, port = srv.serve(0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/?token={srv.TOKEN}"

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyRegular)

    # 行程其實是 venv 的 python，若不指定，Dock 會顯示 Python 的火箭圖示
    icns = Path(__file__).resolve().parent.parent / "dist" / \
        f"{'Document Translator'}.app" / "Contents" / "Resources" / "AppIcon.icns"
    env_icns = os.environ.get("DT_ICNS")
    for cand in (Path(env_icns) if env_icns else None, icns):
        if cand and cand.exists():
            img = NSImage.alloc().initWithContentsOfFile_(str(cand))
            if img:
                app.setApplicationIconImage_(img)
            break

    build_menu()

    style = (NSTitledWindowMask | NSClosableWindowMask
             | NSMiniaturizableWindowMask | NSResizableWindowMask)
    win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0, 0, MIN_W, MIN_H), style, NSBackingStoreBuffered, False)
    win.setTitle_(APP_NAME)
    win.setMinSize_((MIN_W, MIN_H))
    win.center()

    delegate = Delegate.alloc().initWithURL_(url)
    app.setDelegate_(delegate)

    cfg = WKWebViewConfiguration.alloc().init()
    web = WKWebView.alloc().initWithFrame_configuration_(
        win.contentView().bounds(), cfg)
    web.setAutoresizingMask_(2 | 16)          # 寬高隨視窗縮放
    web.setUIDelegate_(delegate)
    web.setNavigationDelegate_(delegate)
    web.loadRequest_(NSURLRequest.requestWithURL_(NSURL.URLWithString_(url)))

    win.contentView().addSubview_(web)
    win.setTitle_(APP_NAME)          # 內容組好後再設一次，否則標題列是空的
    win.makeKeyAndOrderFront_(None)
    app.activateIgnoringOtherApps_(True)
    app.run()


if __name__ == "__main__":
    main()
