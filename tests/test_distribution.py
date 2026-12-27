"""配布の形を確かめる。文の良し悪しと、読んだモデルが従うかは見ない。"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILLS = {p.parent.name: p.read_text(encoding="utf-8") for p in sorted((ROOT / "skills").glob("*/SKILL.md"))}
ENTRIES = {"bb-writ", "conduct", "unknowns", "explore", "interrogate", "delegate", "reflect", "correct"}
# クラウドのスレッドに無いもの。スキルが前提にすると、読んだモデルが無い道具を呼ぶ
ABSENT = re.compile(r"Codex|Grok|Antigravity|専用ログイン|別系統|CLAUDE_CONFIG_DIR|\bgh (?:run|repo) |`gh (?:pr|issue) \w|--host\b|~/\.config/bb-writ|(?<!<!-- )bb-writ:[a-z]")


def undefined_skills(text, names):
    """text が名指しするスキルのうち、names に無いもの。"""
    named = set(re.findall(r"bb-writ-cloud:([a-z][a-z-]*)", text)) | set(re.findall(r"`((?:principle|playbook|create)-[a-z-]+)`", text))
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

    def test_every_skill_of_bb_writ_is_here(self):
        self.assertLessEqual(ENTRIES, set(SKILLS))
        self.assertEqual((len(SKILLS), len([n for n in SKILLS if n.startswith("principle-")])), (39, 18))

    def test_each_skill_is_named_after_its_folder_and_can_be_called_by_the_model(self):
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
        for name, text in SKILLS.items():
            with self.subTest(skill=name):
                self.assertEqual(undefined_skills(text, SKILLS), set())
        self.assertEqual(undefined_skills("`bb-writ-cloud:gone` と `principle-gone`、`bb-writ-cloud:conduct`", SKILLS), {"gone", "principle-gone"})

    def test_no_skill_or_script_relies_on_what_the_cloud_does_not_have(self):
        texts = {**SKILLS, **{p.name: p.read_text(encoding="utf-8") for p in (ROOT / "scripts").glob("*.py")}}
        for name, text in texts.items():
            with self.subTest(name):
                for said in ("`gh pr`・`gh issue`・`gh run` は 403", "gh pr・gh run は使えない", '"-h", "--host"'):  # 使えないと書く文と、sudo の引数の表
                    text = text.replace(said, "")
                self.assertEqual([m.group(0) for m in ABSENT.finditer(text)], [])

    def test_every_script_a_skill_calls_is_shipped(self):
        for name, text in SKILLS.items():
            for path in re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([\w./-]+)", text):
                with self.subTest(skill=name, path=path):
                    self.assertTrue((ROOT / path).is_file())


if __name__ == "__main__":
    unittest.main()
