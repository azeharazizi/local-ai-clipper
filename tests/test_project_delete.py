"""
Backend tests for DELETE /api/projects/{project_id}.

Run from the project root:
    PYTHONPATH=. ./venv/bin/python -m unittest tests.test_project_delete -v

The app resolves its database and storage from the current working directory, so the tests
run inside a temporary directory and never touch the real storage/ folder.
"""
import os
import sys
import json
import shutil
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ORIGINAL_CWD = REPO_ROOT
_TMP = os.path.realpath(tempfile.mkdtemp(prefix="clipper_delete_test_"))
os.chdir(_TMP)
sys.path.insert(0, REPO_ROOT)

from fastapi.testclient import TestClient  # noqa: E402
from apps.api import main  # noqa: E402
from apps.api.database import SessionLocal, Project, Transcript, ClipCandidateModel, ExportRecord  # noqa: E402
from apps.api.project_storage import collect_project_paths, delete_paths, ProjectStorageError  # noqa: E402
from core.ai.gemini_provider import GeminiProvider  # noqa: E402

STORAGE = os.path.join(_TMP, "storage")
client = TestClient(main.app)


def tearDownModule():
    os.chdir(_ORIGINAL_CWD)
    shutil.rmtree(_TMP, ignore_errors=True)


def _write(path: str, content: str = "x") -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


def make_project(project_id: str, segment_text: str = "halo", clips: int = 5, status: str = "ready"):
    """Create a project with DB rows and every kind of asset the real pipeline writes."""
    files = {
        "video": _write(os.path.join(STORAGE, "uploads", f"{project_id}.mp4")),
        "info": _write(os.path.join(STORAGE, "uploads", f"{project_id}.info.json"), "{}"),
        "partial": _write(os.path.join(STORAGE, "uploads", f"{project_id}.f137.mp4.part")),
        "audio": _write(os.path.join(STORAGE, "audio", f"{project_id}.wav")),
        "transcript": _write(os.path.join(STORAGE, "transcripts", f"{project_id}.json"), "{}"),
    }
    segments = [{"id": 0, "start": 0.0, "end": 2.0, "text": segment_text}]
    files["gemini_cache"] = _write(GeminiProvider().cache_path_for_transcript({"segments": segments}), "[]")

    db = SessionLocal()
    db.add(Project(id=project_id, title=f"Test {project_id}", source_type="youtube",
                   file_path=files["video"], status=status, job_state="COMPLETED", stage="Ready"))
    db.add(Transcript(project_id=project_id, full_text=segment_text, segments_json=json.dumps(segments), words_json="[]"))
    for i in range(1, clips + 1):
        clip_id = f"{project_id}-clip-{i}"
        db.add(ClipCandidateModel(id=clip_id, project_id=project_id, start_time=i * 10.0, end_time=i * 10.0 + 30,
                                  duration=30.0, hook=f"hook {i}", crop_keyframes_json="[]", captions_json="[]"))
        files[f"tracking_{i}"] = _write(os.path.join(STORAGE, "tracking_cache", f"{project_id}_{i * 10.0:.2f}_{i * 10.0 + 30:.2f}_v3.json"), "{}")
        files[f"caption_png_{i}"] = _write(os.path.join(STORAGE, "previews", f"{clip_id}_captions", "cap_000.png"))
        files[f"export_{i}"] = _write(os.path.join(STORAGE, "exports", f"export_{project_id}_{clip_id}.mp4"))
        db.add(ExportRecord(id=f"exp-{project_id[-4:]}{i}", project_id=project_id, clip_id=clip_id,
                            output_path=files[f"export_{i}"]))
    files["export_tmp"] = _write(os.path.join(STORAGE, "exports", f"export_{project_id}_{project_id}-clip-1.tmp.mp4"))
    files["export_1x1"] = _write(os.path.join(STORAGE, "exports", f"export_{project_id}_{project_id}-clip-1_1x1.mp4"))
    db.commit()
    db.close()
    return files


def db_counts(project_id: str):
    db = SessionLocal()
    try:
        return {
            "project": db.query(Project).filter(Project.id == project_id).count(),
            "transcript": db.query(Transcript).filter(Transcript.project_id == project_id).count(),
            "clips": db.query(ClipCandidateModel).filter(ClipCandidateModel.project_id == project_id).count(),
            "exports": db.query(ExportRecord).filter(ExportRecord.project_id == project_id).count(),
        }
    finally:
        db.close()


class DeleteProjectTests(unittest.TestCase):

    def test_a_to_e_delete_project_with_five_clips_keeps_other_project(self):
        target = make_project("proj-aaaa0001", "target transcript")
        other = make_project("proj-aaaa0002", "other transcript")
        self.assertEqual(db_counts("proj-aaaa0001"), {"project": 1, "transcript": 1, "clips": 5, "exports": 5})

        res = client.delete("/api/projects/proj-aaaa0001")
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertTrue(body["success"])
        self.assertEqual(body["project_id"], "proj-aaaa0001")

        # B: every DB row of the project is gone
        self.assertEqual(db_counts("proj-aaaa0001"), {"project": 0, "transcript": 0, "clips": 0, "exports": 0})
        self.assertEqual(client.get("/api/projects/proj-aaaa0001").status_code, 404)
        # C + D: source video, audio, transcript, caches, previews and exports are gone
        for name, path in target.items():
            self.assertFalse(os.path.lexists(path), f"{name} still on disk: {path}")
        self.assertFalse(os.path.exists(os.path.join(STORAGE, "previews", "proj-aaaa0001-clip-1_captions")))
        # E: the other project is untouched (files and rows)
        for name, path in other.items():
            self.assertTrue(os.path.exists(path), f"other project's {name} was deleted: {path}")
        self.assertEqual(db_counts("proj-aaaa0002"), {"project": 1, "transcript": 1, "clips": 5, "exports": 5})
        self.assertIn("proj-aaaa0002", [p["id"] for p in client.get("/api/projects").json()])
        # storage directories themselves survive
        for sub in ["uploads", "audio", "transcripts", "tracking_cache", "previews", "exports", "ai_cache"]:
            self.assertTrue(os.path.isdir(os.path.join(STORAGE, sub)), f"storage/{sub} was removed")

    def test_f_delete_with_assets_already_missing(self):
        files = make_project("proj-aaaa0003", "partially missing")
        for name in ["video", "audio", "transcript", "export_1", "gemini_cache"]:
            os.remove(files[name])
        shutil.rmtree(os.path.join(STORAGE, "previews", "proj-aaaa0003-clip-2_captions"))

        res = client.delete("/api/projects/proj-aaaa0003")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(db_counts("proj-aaaa0003")["project"], 0)
        for name, path in files.items():
            self.assertFalse(os.path.lexists(path), f"{name} still on disk")

    def test_f2_delete_project_with_no_assets_at_all(self):
        db = SessionLocal()
        db.add(Project(id="proj-aaaa0004", title="No files", file_path="/nonexistent/proj-aaaa0004.mp4", status="failed"))
        db.commit()
        db.close()
        res = client.delete("/api/projects/proj-aaaa0004")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["deleted_items"], 0)
        self.assertEqual(db_counts("proj-aaaa0004")["project"], 0)

    def test_i_deleted_project_stays_deleted_after_restart(self):
        make_project("proj-aaaa0005", "restart check")
        self.assertEqual(client.delete("/api/projects/proj-aaaa0005").status_code, 200)
        # A restart re-runs init_db and opens fresh connections: the project must not come back
        from apps.api.database import init_db, engine
        engine.dispose()
        init_db()
        self.assertEqual(db_counts("proj-aaaa0005")["project"], 0)
        self.assertNotIn("proj-aaaa0005", [p["id"] for p in client.get("/api/projects").json()])

    def test_unknown_project_is_404_and_deletes_nothing(self):
        keep = _write(os.path.join(STORAGE, "uploads", "proj-bbbb0001.mp4"))  # orphan file, no DB row
        res = client.delete("/api/projects/proj-bbbb0001")
        self.assertEqual(res.status_code, 404)
        self.assertTrue(os.path.exists(keep))

    def test_processing_project_is_not_deleted(self):
        files = make_project("proj-aaaa0006", "busy", clips=1, status="processing")
        res = client.delete("/api/projects/proj-aaaa0006")
        self.assertEqual(res.status_code, 409)
        self.assertTrue(os.path.exists(files["video"]))
        self.assertEqual(db_counts("proj-aaaa0006")["project"], 1)

    def test_shared_gemini_cache_is_kept_while_another_project_uses_it(self):
        a = make_project("proj-aaaa0007", "same video imported twice", clips=1)
        b = make_project("proj-aaaa0008", "same video imported twice", clips=1)
        self.assertEqual(a["gemini_cache"], b["gemini_cache"])
        self.assertEqual(client.delete("/api/projects/proj-aaaa0007").status_code, 200)
        self.assertTrue(os.path.exists(b["gemini_cache"]), "shared Gemini cache removed while still in use")
        self.assertEqual(client.delete("/api/projects/proj-aaaa0008").status_code, 200)
        self.assertFalse(os.path.exists(b["gemini_cache"]), "Gemini cache not removed with its last project")

    # ------------------------------------------------------------------ J: no arbitrary deletion

    def test_j_malicious_ids_cannot_delete_anything(self):
        outside = _write(os.path.join(_TMP, "outside.txt"), "keep me")
        env_file = _write(os.path.join(_TMP, ".env.keep"), "SECRET=1")
        victim = make_project("proj-aaaa0009", "victim", clips=1)
        attempts = [
            "..", "../..", "..%2F..%2Foutside.txt", "%2E%2E%2F%2E%2E", "proj-aaaa0009%2F..%2F..",
            "proj-aaaa0009/../../outside.txt", "*", "proj-*", "proj-aaaa000?", "proj-aaaa0009*",
            "storage", "uploads", "/etc/hosts", "%2Fetc%2Fhosts", "proj-AAAA0009", "proj-aaaa0009 ",
            "proj-aaaa00090", "proj-aaaa000",
        ]
        for attempt in attempts:
            res = client.delete(f"/api/projects/{attempt}")
            self.assertIn(res.status_code, (400, 404, 405), f"{attempt!r} -> {res.status_code} {res.text[:80]}")
        self.assertTrue(os.path.exists(outside))
        self.assertTrue(os.path.exists(env_file))
        for name, path in victim.items():
            self.assertTrue(os.path.exists(path), f"{name} deleted by a malicious id")
        self.assertEqual(db_counts("proj-aaaa0009")["project"], 1)
        self.assertTrue(os.path.isdir(STORAGE))

    def test_j_a_body_with_paths_is_ignored(self):
        outside = _write(os.path.join(_TMP, "outside2.txt"), "keep me")
        make_project("proj-aaaa0010", "body ignored", clips=1)
        res = client.request("DELETE", "/api/projects/proj-aaaa0010",
                             json={"path": outside, "paths": [outside, _TMP], "storage_root": _TMP})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(os.path.exists(outside), "a path sent by the client was deleted")

    def test_j_symlinks_are_unlinked_not_followed(self):
        make_project("proj-aaaa0011", "symlink", clips=1)
        precious_dir = os.path.join(_TMP, "precious")
        precious_file = _write(os.path.join(precious_dir, "data.txt"), "important")
        link_file = os.path.join(STORAGE, "uploads", "proj-aaaa0011.link.mp4")
        link_dir = os.path.join(STORAGE, "previews", "proj-aaaa0011-clip-9_captions")
        os.symlink(precious_file, link_file)
        os.symlink(precious_dir, link_dir)
        res = client.delete("/api/projects/proj-aaaa0011")
        self.assertEqual(res.status_code, 200, res.text)
        self.assertFalse(os.path.lexists(link_file))
        self.assertFalse(os.path.lexists(link_dir))
        self.assertTrue(os.path.exists(precious_file), "deletion followed a symlink out of storage")

    def test_j_storage_helpers_reject_bad_ids_and_outside_paths(self):
        for bad in ["", "..", "proj-", "proj-zzzzzzzz", "proj-aaaa0001/..", "*"]:
            with self.assertRaises(ProjectStorageError):
                collect_project_paths(bad)
        outside = _write(os.path.join(_TMP, "outside3.txt"), "keep me")
        result = delete_paths([
            {"path": outside, "category": "x"},
            {"path": STORAGE, "category": "x"},
            {"path": os.path.join(STORAGE, "uploads"), "category": "x"},
            {"path": os.path.join(STORAGE, "uploads", "..", "..", "outside3.txt"), "category": "x"},
        ])
        self.assertEqual(result["deleted"], 0)
        self.assertEqual(len(result["errors"]), 4)
        self.assertTrue(os.path.exists(outside))
        self.assertTrue(os.path.isdir(os.path.join(STORAGE, "uploads")))

    def test_prefix_does_not_match_neighbouring_ids(self):
        make_project("proj-aaaa0012", "prefix", clips=1)
        neighbours = [
            _write(os.path.join(STORAGE, "uploads", "proj-aaaa00120.mp4")),
            _write(os.path.join(STORAGE, "uploads", "xproj-aaaa0012.mp4")),
            _write(os.path.join(STORAGE, "exports", "export_proj-aaaa00129_clip.mp4")),
            _write(os.path.join(STORAGE, "previews", "test_overlay_bold.png")),
        ]
        self.assertEqual(client.delete("/api/projects/proj-aaaa0012").status_code, 200)
        for path in neighbours:
            self.assertTrue(os.path.exists(path), f"unrelated file deleted: {path}")


if __name__ == "__main__":
    unittest.main()
