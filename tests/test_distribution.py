"""配布の形を確かめる。文の良し悪しと、読んだモデルが従うかは見ない。"""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = {p.parent.name: p.read_text(encoding="utf-8") for p in sorted((ROOT / "skills").glob("*/SKILL.md"))}


def undefined_skills(text, names):
    """text が名指しするスキルのうち、names に無いもの。"""
    named = set(re.findall(r"bb-writ-cloud:([a-z][a-z-]*)", text)) | set(re.findall(r"`(principle-[a-z-]+)`", text))
    return named - set(names)


class TestDistribution(unittest.TestCase):
    def test_manifests_agree_on_name_and_version(self):
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
        [entry] = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))["plugins"]
        self.assertEqual((plugin["name"], plugin["version"]), (entry["name"], entry["version"]))

    def test_each_skill_is_named_after_its_folder_and_can_be_called_by_the_model(self):
        self.assertIn("start", SKILLS)
        for name, text in SKILLS.items():
            with self.subTest(skill=name):
                head = text.split("---", 2)[1]
                self.assertIn(f"\nname: {name}\n", head)
                self.assertRegex(head, r"\ndescription: \S")
                self.assertNotIn("disable-model-invocation", head)

    def test_every_skill_named_in_the_texts_exists(self):
        for name, text in SKILLS.items():
            with self.subTest(skill=name):
                self.assertEqual(undefined_skills(text, SKILLS), set())

    def test_a_name_of_a_missing_skill_is_found(self):
        self.assertEqual(undefined_skills("`bb-writ-cloud:gone` と `principle-gone`、`bb-writ-cloud:start`", SKILLS), {"gone", "principle-gone"})


if __name__ == "__main__":
    unittest.main()
