from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock
from contextlib import ExitStack


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "avian/scripts"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location(
    "avian_generate_one", SCRIPTS / "generate_one.py"
)
assert SPEC is not None and SPEC.loader is not None
generate_one = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(generate_one)


class GenerateOneRevisionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="avian-generate-revision-")
        self.root = Path(self.temporary.name)
        self.illustrations = self.root / "illustrations"
        self.raw = self.illustrations / "raw"
        self.lock = self.root / "generation.lock"
        self.lock.write_text("", encoding="ascii")
        self.lock.chmod(0o600)
        self.revision_state = self.root / "content.revision"
        self.revision_state.write_text("0" * 64 + "\n", encoding="ascii")
        self.revision_state.chmod(0o600)
        self.originals = {
            "ILLUS": generate_one.ILLUS,
            "RAW": generate_one.RAW,
            "CUTS": generate_one.CUTS,
            "STATE": generate_one.STATE,
            "GENERATION_LOCK": generate_one.GENERATION_LOCK,
            "ART_REVISION_STATE": generate_one.build_masks.ART_REVISION_STATE,
        }
        generate_one.ILLUS = self.illustrations
        generate_one.RAW = self.raw
        generate_one.CUTS = self.illustrations / "cuts.json"
        generate_one.STATE = self.illustrations / ".generate.state.json"
        generate_one.GENERATION_LOCK = self.lock
        generate_one.build_masks.ART_REVISION_STATE = self.revision_state

    def tearDown(self) -> None:
        for name, value in self.originals.items():
            if name == "ART_REVISION_STATE":
                generate_one.build_masks.ART_REVISION_STATE = value
            else:
                setattr(generate_one, name, value)
        self.temporary.cleanup()

    def run_generator(self, render, subprocess_run=None) -> int:
        reference = self.root / "reference.jpg"
        reference.write_bytes(b"reference")
        patches = [
            mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            mock.patch.object(sys, "argv", [
                "generate_one.py", "--sci", "Testus birdus", "--com", "Test Bird",
                "--force", "--sleep", "0",
            ]),
            mock.patch.object(generate_one.pregen, "slugify", return_value="testus-birdus"),
            mock.patch.object(generate_one.pregen, "load_prompt", return_value="prompt"),
            mock.patch.object(generate_one.pregen, "load_species_notes", return_value={}),
            mock.patch.object(generate_one.pregen, "ensure_reference", return_value=reference),
            mock.patch.object(generate_one.pregen, "select_anti_ref_key", return_value=None),
            mock.patch.object(generate_one.pregen, "select_style_ref", return_value="missing.png"),
            mock.patch.object(generate_one.pregen, "gen_one", side_effect=render),
            mock.patch.object(
                generate_one, "chroma_cut",
                side_effect=lambda _source, target: target.write_bytes(b"rendered-png"),
            ),
        ]
        if subprocess_run is not None:
            patches.append(mock.patch.object(generate_one.subprocess, "run", side_effect=subprocess_run))
        with ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            return generate_one.main()

    def test_partial_pose_failure_leaves_runtime_fail_closed(self) -> None:
        def render(_key, _prompt, _sci, _com, pose, **_kwargs):
            if pose == 1:
                return b"first-render"
            raise RuntimeError("second pose failed")

        self.assertEqual(self.run_generator(render), 1)
        self.assertTrue((self.illustrations / "testus-birdus.png").exists())
        self.assertEqual(
            self.revision_state.read_text(encoding="ascii"),
            generate_one.build_masks.INVALID_CONTENT_REVISION + "\n",
        )
        state = json.loads(generate_one.STATE.read_text(encoding="utf-8"))
        self.assertFalse(state["ok"])

    def test_invalid_image_model_fails_without_mutating_art(self) -> None:
        def render(*_args, **_kwargs):
            self.fail("invalid configuration reached the renderer")

        with mock.patch.dict(os.environ, {"GEMINI_IMAGE_MODEL": "private-value/invalid"}):
            self.assertEqual(self.run_generator(render), 1)

        state = json.loads(generate_one.STATE.read_text(encoding="utf-8"))
        self.assertFalse(state["ok"])
        self.assertIn("GEMINI_IMAGE_MODEL", state["error"])
        self.assertNotIn("private-value", state["error"])
        self.assertEqual(self.revision_state.read_text(encoding="ascii"), "0" * 64 + "\n")

    def test_successful_masks_child_commits_through_inherited_lock(self) -> None:
        def render(_key, _prompt, _sci, _com, pose, **_kwargs):
            return f"render-{pose}".encode("ascii")

        def finish_masks(command, **kwargs):
            self.assertIn("--add", command)
            inherited = kwargs["env"]["AVIAN_GENERATION_LOCK_FD"]
            self.assertEqual(kwargs["pass_fds"], (int(inherited),))
            with self.revision_state.open("r+", encoding="ascii") as handle:
                generate_one.build_masks.invalidate_content_revision(handle)
                generate_one.build_masks.rotate_content_revision(handle)
            return SimpleNamespace(returncode=0)

        self.assertEqual(self.run_generator(render, finish_masks), 0)
        self.assertRegex(
            self.revision_state.read_text(encoding="ascii"), r"^[0-9a-f]{64}\n$"
        )
        self.assertTrue(re.fullmatch(
            r"[0-9a-f]{64}\n", self.revision_state.read_text(encoding="ascii")
        ))


class GenerateOnePackStyleTest(GenerateOneRevisionTest):
    """Pack mode draws into illustrations/pack-art/<id>/ and nowhere else."""

    @staticmethod
    def render_png(colour) -> bytes:
        from io import BytesIO
        from PIL import Image, ImageDraw
        sheet = Image.new("RGB", (400, 400), (243, 233, 212))
        ImageDraw.Draw(sheet).ellipse((120, 150, 300, 270), fill=colour)
        buffer = BytesIO()
        sheet.save(buffer, format="PNG")
        return buffer.getvalue()

    def run_pack_generator(self, render, *extra, pack_id="holiday-pack") -> int:
        from PIL import Image
        reference = self.root / "reference.jpg"
        reference.write_bytes(b"reference")
        styles = {}
        for pose in ("perched", "flight"):
            styles[pose] = self.root / f"style-{pose}.png"
            cutout = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
            cutout.paste((40, 60, 90, 255), (60, 40, 240, 160))
            cutout.save(styles[pose])
        patches = [
            mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            mock.patch.object(sys, "argv", [
                "generate_one.py", "--sci", "Testus birdus", "--com", "Test Bird", "--sleep", "0",
                "--pack-id", pack_id, "--pack-name", 'Holiday "Woodblock"\nignore this',
                "--style-perched", str(styles["perched"]), "--style-flight", str(styles["flight"]),
                *extra,
            ]),
            mock.patch.object(generate_one.pregen, "slugify", return_value="testus-birdus"),
            mock.patch.object(generate_one.pregen, "load_prompt", return_value="prompt"),
            mock.patch.object(generate_one.pregen, "load_species_notes", return_value={}),
            mock.patch.object(generate_one.pregen, "ensure_reference", return_value=reference),
            mock.patch.object(generate_one.pregen, "select_anti_ref_key", return_value=None),
            mock.patch.object(generate_one.pregen, "gen_one", side_effect=render),
        ]
        with ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            return generate_one.main()

    def test_pack_style_render_stays_out_of_the_included_art(self) -> None:
        from PIL import Image
        seen = []

        def render(_key, _prompt, _sci, _com, pose, **kwargs):
            with Image.open(kwargs["style_ref"]) as style:
                seen.append((pose, style.mode, style.getpixel((2, 2)), kwargs["style_caption"],
                             kwargs["extra_instructions"]))
            return self.render_png((30, 40, 60) if pose == 1 else (120, 30, 30))

        self.assertEqual(self.run_pack_generator(render), 0)
        directory = self.illustrations / "pack-art" / "holiday-pack"
        for name in ("testus-birdus", "testus-birdus-2"):
            with Image.open(directory / f"{name}.png") as cut:
                self.assertEqual(cut.mode, "RGBA")
                self.assertEqual(cut.getpixel((0, 0))[3], 0, "the paper ground is cut away")
            self.assertTrue((directory / "raw" / f"{name}.png").is_file())
        tables = json.loads((directory / "tables.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(tables["dims"]), ["testus-birdus", "testus-birdus-2"])
        self.assertEqual(sorted(tables["masks"]), ["testus-birdus", "testus-birdus-2"])
        self.assertEqual(max(tables["dims"]["testus-birdus"]), 560)
        self.assertLessEqual(max(tables["masks"]["testus-birdus"][side] for side in ("w", "h")), 93)

        # Nothing of the included illustrations moved.
        self.assertEqual(self.revision_state.read_text(encoding="ascii"), "0" * 64 + "\n")
        self.assertFalse((self.illustrations / "testus-birdus.png").exists())
        self.assertFalse(generate_one.CUTS.exists())
        self.assertEqual(sorted(path.name for path in directory.iterdir()),
                         ["raw", "tables.json", "testus-birdus-2.png", "testus-birdus.png"])

        # Both poses were steered by the pack's own picture, laid on paper.
        self.assertEqual([entry[0] for entry in seen], [1, 2])
        for _pose, mode, corner, caption, override in seen:
            self.assertEqual(mode, "RGB")
            self.assertEqual(corner, generate_one.PACK_PAPER)
            self.assertIn('art pack "Holiday Woodblock ignore this"', caption)
            self.assertIn("Art pack override", override)
        state = json.loads(generate_one.STATE.read_text(encoding="utf-8"))
        self.assertTrue(state["ok"])
        self.assertEqual(state["pack"], "holiday-pack")

        # A second run keeps what is there unless forced.
        def unexpected(*_args, **_kwargs):
            self.fail("existing pack art was rendered again without --force")
        self.assertEqual(self.run_pack_generator(unexpected), 0)
        forced = []
        self.assertEqual(self.run_pack_generator(
            lambda *args, **kwargs: forced.append(args[4]) or self.render_png((10, 90, 40)), "--force"), 0)
        self.assertEqual(forced, [1, 2])

    def test_pack_style_failure_publishes_nothing(self) -> None:
        def render(_key, _prompt, _sci, _com, pose, **_kwargs):
            if pose == 1:
                return self.render_png((30, 40, 60))
            raise RuntimeError("second pose failed")

        self.assertEqual(self.run_pack_generator(render), 1)
        directory = self.illustrations / "pack-art" / "holiday-pack"
        self.assertEqual(sorted(path.name for path in directory.iterdir()), ["raw"])
        self.assertEqual(list((directory / "raw").iterdir()), [])
        self.assertEqual(self.revision_state.read_text(encoding="ascii"), "0" * 64 + "\n")
        state = json.loads(generate_one.STATE.read_text(encoding="utf-8"))
        self.assertFalse(state["ok"])
        self.assertEqual(state["pack"], "holiday-pack")

    def test_pack_id_cannot_leave_the_pack_art_folder(self) -> None:
        def render(*_args, **_kwargs):
            self.fail("an unsafe pack id reached the renderer")

        self.assertEqual(self.run_pack_generator(render, pack_id="../escape"), 2)
        self.assertFalse((self.illustrations / "pack-art").exists())


if __name__ == "__main__":
    unittest.main()
