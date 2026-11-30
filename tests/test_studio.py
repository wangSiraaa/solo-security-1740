from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from subtitle_studio import FontStudio, LayoutProfile  # noqa: E402
from subtitle_studio.acceptance import run_acceptance  # noqa: E402
from subtitle_studio.errors import LicenseError, PackageQuotaError, StaleAdmissionError  # noqa: E402

PACKAGES = ROOT / "packages"


def _layered_joint_package() -> dict:
    return {
        "id": "joint-dots",
        "artists": {
            "jia": {"name": "甲"},
            "yi": {"name": "乙"},
        },
        "layers": {
            "jia-layer": {"owners": ["jia"]},
            "yi-layer": {"owners": ["yi"]},
        },
        "glyphs": {
            "三": "joint",
            "甲": "jia_only",
            "?": "ask",
        },
        "fallback": "?",
        "fallback_artists": ["jia"],
        "primitives": {
            "jia_dots": [
                {"op": "square", "x": 0, "y": 0},
                {"op": "square", "x": 1, "y": 0},
            ],
            "yi_append": [
                {"op": "square", "x": 1, "y": 0},
                {"op": "square", "x": 2, "y": 0},
            ],
            "joint": [
                {"op": "ref", "ref": "jia_dots", "layer": "jia-layer"},
                {"op": "ref", "ref": "yi_append", "layer": "yi-layer"},
            ],
            "jia_only": [
                {"op": "ref", "ref": "jia_dots", "layer": "jia-layer"},
            ],
            "ask": [{"op": "square", "x": 0, "y": 0}],
        },
    }


def _erasing_joint_package() -> dict:
    return {
        "id": "joint-dots-erased",
        "artists": {"jia": {"name": "甲"}, "yi": {"name": "乙"}},
        "layers": {
            "jia-layer": {"owners": ["jia"]},
            "yi-layer": {"owners": ["yi"]},
        },
        "glyphs": {"三": "joint"},
        "primitives": {
            "jia_dots": [
                {"op": "square", "x": 0, "y": 0},
                {"op": "square", "x": 1, "y": 0},
            ],
            "yi_replace": [
                {"op": "erase", "x": 1, "y": 0},
                {"op": "square", "x": 1, "y": 0},
                {"op": "square", "x": 2, "y": 0},
            ],
            "joint": [
                {"op": "ref", "ref": "jia_dots", "layer": "jia-layer"},
                {"op": "ref", "ref": "yi_replace", "layer": "yi-layer"},
            ],
        },
    }


def _same_shape_replacement_package() -> dict:
    return {
        "id": "same-dots-new-owner",
        "artists": {"yi": {"name": "乙"}},
        "layers": {"yi-layer": {"owners": ["yi"]}},
        "glyphs": {"三": "all_dots"},
        "primitives": {
            "all_dots": [
                {"op": "square", "x": 0, "y": 0, "layer": "yi-layer"},
                {"op": "square", "x": 1, "y": 0, "layer": "yi-layer"},
                {"op": "square", "x": 2, "y": 0, "layer": "yi-layer"},
            ]
        },
    }


class StudioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = FontStudio(store_dir=self.tmp.name)
        self.fangyuan = self.studio.import_path(PACKAGES / "fangyuan.json")
        self.gewu = self.studio.import_path(PACKAGES / "gewu.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_built_in_acceptance_narrative(self) -> None:
        result = run_acceptance(verbose=False)
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(len(result["checks"]), 8)

    def test_two_packages_and_persisted_canvas_readback(self) -> None:
        self.assertEqual({p["package_id"] for p in self.studio.list_packages()}, {"fangyuan", "gewu"})
        lock = self.studio.lock_layout("启明学校", package_id="gewu", line_width=16)
        again = self.studio.read_canvas(lock["lock_id"])
        self.assertEqual(again.width, 16)
        self.assertEqual(again.height, 6)
        self.assertEqual(again.matrix, lock["canvas"]["matrix"])
        self.assertTrue(all(g["promised_whole"] for g in lock["glyph_results"]))

        # A new studio process rooted at the same store can read the lock.
        reopened = FontStudio(store_dir=self.tmp.name)
        self.assertEqual(reopened.read_canvas(lock["lock_id"]).matrix, again.matrix)

    def test_self_reference_makes_old_admission_stale(self) -> None:
        old_id = self.fangyuan["admission_id"]
        raw = json.loads((PACKAGES / "fangyuan.json").read_text(encoding="utf-8"))
        mutated = copy.deepcopy(raw)
        mutated["primitives"]["yong"].append({"op": "ref", "ref": "yong"})
        revised = self.studio.import_dict(mutated)

        self.assertIn("永", revised["rejected"])
        with self.assertRaises(StaleAdmissionError):
            self.studio.verify_admission(old_id)

        lock = self.studio.lock_layout("永", package_id="fangyuan", line_width=16)
        glyph = lock["glyph_results"][0]
        self.assertEqual(glyph["outcome"], "substituted")
        self.assertEqual(glyph["requested_attempt"]["failure_reason"], "CycleDetected")
        self.assertEqual(lock["canvas"]["filled_cells"], 6)

        restored = self.studio.import_dict(raw)
        self.assertEqual(restored["content_hash"], self.fangyuan["content_hash"])
        self.assertTrue(self.studio.verify_admission(old_id)["valid"])

    def test_narrow_profile_forces_new_whole_or_fallback_decision(self) -> None:
        wide = self.studio.lock_layout("永", package_id="fangyuan", line_width=16)
        narrow = self.studio.lock_layout("永", package_id="fangyuan", line_width=15)
        self.assertNotEqual(wide["canvas"]["matrix"], narrow["canvas"]["matrix"])
        self.assertEqual(narrow["glyph_results"][0]["outcome"], "substituted")

        whole = self.studio.lock_layout(
            "永",
            package_id="fangyuan",
            line_width=15,
            work_budget=40,
            cell_budget=16,
        )
        self.assertEqual(whole["glyph_results"][0]["outcome"], "committed")
        self.assertEqual(whole["glyph_results"][0]["final_attempt"]["cell_writes"], 13)

    def test_duplicate_condition_records_one_decision(self) -> None:
        pack = {
            "id": "dup",
            "glyphs": {"A": "root"},
            "primitives": {
                "a": [
                    {
                        "op": "branch",
                        "when": {"line_width_lte": 10},
                        "then": [{"op": "square", "x": 0, "y": 0}],
                        "else": [{"op": "square", "x": 0, "y": 4}],
                    }
                ],
                "b": [
                    {
                        "op": "branch",
                        "when": {"max_line_width": 10},
                        "then": [{"op": "square", "x": 2, "y": 0}],
                        "else": [{"op": "square", "x": 2, "y": 4}],
                    }
                ],
                "root": [{"ref": "a"}, {"ref": "b"}],
            },
        }
        self.studio.import_dict(pack)
        lock = self.studio.lock_layout("A", package_id="dup", line_width=10)
        self.assertEqual(len(lock["condition_decisions"]), 1)
        self.assertEqual(lock["condition_decisions"][0]["occurrences"], 2)
        self.assertEqual(lock["condition_decisions"][0]["result"], True)

    def test_classic_cut_is_all_admitted(self) -> None:
        cut = self.studio.classic_cut("fangyuan")
        imported = self.studio.import_dict(cut)
        self.assertEqual(set(imported["classic_glyphs"]), set(cut["glyphs"]))
        lock = self.studio.lock_layout("启明学校", package_id=cut["id"], mode="classic", line_width=16)
        self.assertEqual(lock["promise"], "whole_line_install_time_guaranteed")

    def test_package_byte_quota_checked(self) -> None:
        from subtitle_studio.profiles import ImportLimits

        small = FontStudio(import_limits=ImportLimits(max_package_bytes=128))
        with self.assertRaises(PackageQuotaError):
            small.import_path(PACKAGES / "fangyuan.json")

    def test_layered_ink_records_final_rights_holder_for_each_cell(self) -> None:
        self.studio.import_dict(_layered_joint_package())
        lock = self.studio.lock_layout("三", package_id="joint-dots", line_width=8)
        self.assertEqual(lock["canvas"]["matrix"][0][:3], [1, 1, 1])
        claims = {(item["x"], item["y"]): item["artists"] for item in lock["cell_claims"]}
        self.assertEqual(claims[(0, 0)], ["jia"])
        self.assertEqual(claims[(1, 0)], ["jia"])
        self.assertEqual(claims[(2, 0)], ["yi"])
        self.assertEqual(lock["rights_holders"], ["jia", "yi"])
        self.assertEqual(lock["artist_usage"]["jia"], {"ink_cells": 2, "share": 2 / 3})
        self.assertEqual(lock["artist_usage"]["yi"], {"ink_cells": 1, "share": 1 / 3})

    def test_one_stroke_can_have_multiple_rights_holders(self) -> None:
        pack = {
            "id": "shared-stroke",
            "artists": ["jia", "yi"],
            "layers": {"shared": {"owners": ["jia", "yi"]}},
            "glyphs": {"点": "dot"},
            "primitives": {"dot": [{"op": "square", "x": 0, "y": 0, "layer": "shared"}]},
        }
        self.studio.import_dict(pack)
        lock = self.studio.lock_layout("点", package_id="shared-stroke", line_width=4)
        self.assertEqual(lock["cell_claims"][0]["artists"], ["jia", "yi"])
        self.assertEqual(lock["artist_usage"]["jia"]["share"], 1.0)
        self.assertEqual(lock["artist_usage"]["yi"]["share"], 1.0)

    def test_primitive_object_can_default_layer_for_its_ops(self) -> None:
        pack = {
            "id": "primitive-default-rights",
            "artists": ["jia"],
            "layers": {"jia-layer": {"owners": ["jia"]}},
            "glyphs": {"点": "dot"},
            "primitives": {
                "dot": {
                    "layer": "jia-layer",
                    "ops": [{"op": "square", "x": 0, "y": 0}],
                }
            },
        }
        self.studio.import_dict(pack)
        lock = self.studio.lock_layout("点", package_id="primitive-default-rights", line_width=4)
        self.assertEqual(lock["cell_claims"][0]["artists"], ["jia"])

    def test_white_erase_removes_old_owner_before_repainting(self) -> None:
        self.studio.import_dict(_erasing_joint_package())
        lock = self.studio.lock_layout("三", package_id="joint-dots-erased", line_width=8)
        self.assertEqual(lock["canvas"]["matrix"][0][:3], [1, 1, 1])
        claims = {(item["x"], item["y"]): item["artists"] for item in lock["cell_claims"]}
        self.assertEqual(claims[(0, 0)], ["jia"])
        self.assertEqual(claims[(1, 0)], ["yi"])
        self.assertEqual(claims[(2, 0)], ["yi"])
        events = lock["provenance_events"]
        self.assertEqual([event["op"] for event in events[:3]], ["block", "block", "erase"])
        self.assertEqual(events[2]["before"], [1])
        self.assertEqual(events[2]["after"], [0])
        self.assertEqual(events[2]["artists"], ["yi"])

    def test_same_canvas_with_different_rights_is_a_new_plate_use(self) -> None:
        self.studio.import_dict(_layered_joint_package())
        replacement = self.studio.import_dict(_same_shape_replacement_package())
        first = self.studio.lock_layout("三", package_id="joint-dots", line_width=8)
        second = self.studio.lock_layout("三", package_id=replacement["package_id"], line_width=8)
        self.assertEqual(first["canvas"]["matrix"], second["canvas"]["matrix"])
        self.assertNotEqual(first["package_hash"], second["package_hash"])
        self.assertEqual(second["rights_holders"], ["yi"])

        publication = "joint-magazine"
        region = "cn"
        for artist in ("jia", "yi"):
            self.studio.register_contract(artist, publication, region, 2)
        first_proof = self.studio.sign_page_proof(first["lock_id"], publication_id=publication, region=region)
        second_proof = self.studio.sign_page_proof(second["lock_id"], publication_id=publication, region=region)
        self.assertEqual(first_proof["status"], "signed")
        self.assertEqual(second_proof["status"], "signed")
        self.assertNotEqual(first_proof["proof_id"], second_proof["proof_id"])
        self.assertEqual(self.studio.artist_account("jia")["plate_uses"], 1)
        self.assertEqual(self.studio.artist_account("yi")["plate_uses"], 2)

    def test_contract_quota_and_revocation_control_signed_page_proofs(self) -> None:
        self.studio.import_dict(_layered_joint_package())
        joint = self.studio.lock_layout("三", package_id="joint-dots", line_width=8)
        solo = self.studio.lock_layout("甲", package_id="joint-dots", line_width=8)
        publication = "joint-magazine"
        region = "cn"
        self.studio.register_contract("jia", publication, region, 2)
        self.studio.register_contract("yi", publication, region, 1)

        proof = self.studio.sign_page_proof(joint["lock_id"], publication_id=publication, region=region)
        self.assertEqual(proof["status"], "signed")
        # Re-signing the identical plate reuses the quota and returns the same proof.
        again = self.studio.sign_page_proof(joint["lock_id"], publication_id=publication, region=region)
        self.assertEqual(again["proof_id"], proof["proof_id"])
        self.assertEqual(self.studio.artist_account("jia")["plate_uses"], 1)

        self.studio.revoke_license("yi", publication, region)
        withheld = self.studio.sign_page_proof(joint["lock_id"], publication_id=publication, region=region)
        self.assertEqual(withheld["status"], "withheld")
        self.assertIn("license_revoked", withheld["rights_check"]["artists"][1]["reasons"])

        # A page containing only 甲's ink remains printable after 乙's revocation.
        solo_proof = self.studio.sign_page_proof(solo["lock_id"], publication_id=publication, region=region)
        self.assertEqual(solo_proof["status"], "signed")
        account = self.studio.artist_account("jia")
        self.assertEqual(account["plate_uses"], 2)
        self.assertEqual(account["attributed_ink_cells"], 4)
        with self.assertRaises(LicenseError):
            self.studio.sign_page_proof(
                self.studio.lock_layout("?", package_id="joint-dots", line_width=8)["lock_id"],
                publication_id=publication,
                region=region,
            )

    def test_profile_rejects_bad_mode(self) -> None:
        with self.assertRaises(ValueError):
            LayoutProfile(text="x", mode="weird")


if __name__ == "__main__":
    unittest.main()
