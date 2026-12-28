"""Dropbox folder/file handling in the GitHub clipper worker.

Regression: a Beast Games Dropbox folder share reached yt-dlp, which read
the share webpage and failed. The worker must resolve a folder to ONE
selected file, download it direct (dl=1 / raw=1 / mirror host, Range
parallel), accept application/binary, and never send Dropbox to yt-dlp.
"""
import importlib.util
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "clipper"))
_spec = importlib.util.spec_from_file_location(
    "clipper_worker", os.path.join(os.path.dirname(__file__), "..", "clipper", "worker.py"))
worker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(worker)

FOLDER = ("https://www.dropbox.com/scl/fo/abc123/hash456"
          "?rlkey=secretkey&st=xyz&dl=0")
PICKER_FILE = ("https://www.dropbox.com/scl/fo/abc123/hash456/EPISODE%202/clip.mp4"
               "?rlkey=secretkey&raw=1")


def test_folder_vs_picker_file():
    assert worker._is_dropbox_folder(FOLDER)
    assert not worker._is_dropbox_folder(PICKER_FILE)  # one file inside a folder share
    assert not worker._is_dropbox_folder("https://www.youtube.com/watch?v=x")


def test_mirrors_are_direct_file_downloads():
    mirrors = worker._dropbox_mirrors(PICKER_FILE)
    assert "dl=1" in mirrors[0] and "raw=" not in mirrors[0]
    assert any("raw=1" in m for m in mirrors)
    assert any("dl.dropboxusercontent.com" in m for m in mirrors)
    assert all("rlkey=secretkey" in m for m in mirrors)  # rlkey preserved
    picked_st = worker._dropbox_mirrors(PICKER_FILE + "&st=xyz")
    assert all("st=xyz" in m for m in picked_st)  # st preserved


def test_application_binary_is_video():
    # Dropbox dl=1 serves application/binary; rejecting it caused yt-dlp fallback.
    assert worker._is_video_ct("application/binary")
    assert worker._is_video_ct("video/mp4")
    assert not worker._is_video_ct("text/html")


def test_resolve_folder_uses_selected_picker_file(monkeypatch):
    videos = [
        {"name": "a.mp4", "path": "/EPISODE 1/a.mp4", "size": 5, "url": "https://www.dropbox.com/scl/fo/k/h/EPISODE%201/a.mp4?rlkey=z"},
        {"name": "clip.mp4", "path": "/EPISODE 2/clip.mp4", "size": 3, "url": PICKER_FILE},
    ]
    monkeypatch.setattr(worker, "list_dropbox_videos", lambda url: videos)
    out = worker.resolve_dropbox(FOLDER, {"source_name": "/EPISODE 2/clip.mp4"})
    assert out.startswith(PICKER_FILE) and "st=xyz" in out  # st merged from folder
    first = worker.resolve_dropbox(FOLDER, {})
    assert first.startswith(videos[0]["url"]) and "st=xyz" in first  # first by path, never folder
    assert worker.resolve_dropbox(PICKER_FILE, {}) == PICKER_FILE


def test_dropbox_download_never_calls_ytdlp(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    calls = []
    monkeypatch.setattr(worker, "_try_parallel",
                        lambda url, out: calls.append(url) or False)
    monkeypatch.setattr(worker, "_direct", lambda url, out, headers=None: True)
    monkeypatch.setattr(worker, "sh",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("yt-dlp/ffmpeg called")))
    assert worker._download("job1", "link", PICKER_FILE, {}) == "src.mp4"
    assert calls and "dl=1" in calls[0]


def test_redact_secrets():
    out = worker._redact("postgresql://postgres:palitan@1.2.3.4:5432/postgres "
                         "AQ.abcdefghijklmnop rlkey=secretkey ::add-mask::tok123")
    assert "palitan" not in out and "AQ." not in out
    assert "secretkey" not in out and "tok123" not in out and "1.2.3.4" not in out


def test_resolve_recovers_rlkey_st_from_folder_option(monkeypatch):
    # UI/job dropped rlkey from the folder URL; source_folder still has it.
    seen = {}
    def fake_list(url):
        seen["url"] = url
        return [{"name": "a.mp4", "path": "/a.mp4", "size": 5,
                 "url": "https://www.dropbox.com/scl/fo/k/h/a.mp4"}]  # href dropped params
    monkeypatch.setattr(worker, "list_dropbox_videos", fake_list)
    out = worker.resolve_dropbox(
        "https://www.dropbox.com/scl/fo/abc123/hash456?e=1&dl=0",
        {"source_folder": FOLDER})
    assert "rlkey=secretkey" in seen["url"] and "st=xyz" in seen["url"]
    assert "rlkey=secretkey" in out and "st=xyz" in out
