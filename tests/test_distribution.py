"""配布の形を確かめる。文の良し悪しと、読んだモデルが従うかは見ない。"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = {p.parent.name: p.read_text(encoding="utf-8") for p in sorted((ROOT / "skills").glob("*/SKILL.md"))}


def undefined_skills(text, names):
    """text が名指しする、この集まりのスキルのうち、names に無いもの。"""
    named = set(re.findall(r"bb-writ-cloud:([a-z][a-z-]*)", text)) | set(re.findall(r"`((?:principle|playbook|create|check)-[a-z-]+)`", text))
    return named - set(names)


class TestDistribution(unittest.TestCase):
    def test_manifests_agree_on_name_and_version_and_the_changelog_starts_with_it(self):
        plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
        [entry] = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))["plugins"]
        self.assertEqual((plugin["name"], plugin["version"]), (entry["name"], entry["version"]))
        # claude.ai のマーケットプレイスの追加は、"." を拒否する（claude plugin validate は通す。2026-12-28）
        self.assertEqual(entry["source"], "./")
        first = re.search(r"^## (\S+)", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)
        self.assertEqual(first.group(1), plugin["version"])

    def test_each_skill_is_named_after_its_folder_and_can_be_called_by_the_model(self):
        self.assertTrue(SKILLS)
        for name, text in SKILLS.items():
            with self.subTest(skill=name):
                head = text.split("---", 2)[1]
                self.assertIn(f"\nname: {name}\n", head)
                self.assertRegex(head, r"\ndescription: \S")
                self.assertNotIn("disable-model-invocation", head)
                # claude.ai の登録の検査は、説明の中の山かっこを XML タグと見て、プラグインごと拒否する（2026-12-27）
                description = re.search(r"^description: (.*)$", head, re.M).group(1)
                self.assertNotRegex(description, "[<>]")
                self.assertLessEqual(len(description), 1024)

    def test_every_skill_named_in_the_texts_exists(self):
        texts = {**SKILLS, "README.md": (ROOT / "README.md").read_text(encoding="utf-8")}
        for name, text in texts.items():
            with self.subTest(name):
                self.assertEqual(undefined_skills(text, SKILLS), set())
        self.assertEqual(undefined_skills("`bb-writ-cloud:gone` と `principle-gone`、`bb-writ-cloud:unknowns`", SKILLS), {"gone", "principle-gone"})

    def test_every_file_a_skill_links_to_is_shipped(self):
        for name, text in SKILLS.items():
            for path in re.findall(r"\]\((?!https?:|#)([^)#]+)", text):
                with self.subTest(skill=name, path=path):
                    self.assertTrue((ROOT / "skills" / name / path).is_file())


if __name__ == "__main__":
    unittest.main()
