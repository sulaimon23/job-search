"""Docs, skills and agents must only mention commands, flags, skip codes and files that exist.

Checked mechanically against the argparse tree (`cli._build`), `rules.SKIP_CODES`, the repo tree and `.claude/settings.json`.
Commands of the `setup` group and `config migrate` are tolerated while a checkout does not have them yet; once the CLI has
them they are checked like every other command.
"""
import glob
import json
import os
import re
import unittest

from tests.helpers import REPO
from jobsearch_lib import cli, rules  # noqa: E402

DOC_GLOBS = ["README.md", "CONTRIBUTING.md", "docs/*.md", "references/*.md", ".claude/skills/*/SKILL.md", ".claude/agents/*.md"]
OPTIONAL_COMMANDS = {("setup", None), ("config", "migrate")}  # added by another change; unchecked until the CLI has them
GLOBAL_FLAGS = {"--workspace", "--registry-dir", "--offline", "--rate", "--help", "-h"}
# placeholders and per-user runtime locations that are not files of the repo
NOT_REPO_FILES = re.compile(r"^(job-search-config|cvs|\.job-search-state|job-search-tracker|<)|[<>*{}$]|\.\.\.|^(candidate-profile|cv-selection)\.json$")


def doc_files():
    out = []
    for g in DOC_GLOBS:
        out.extend(sorted(glob.glob(os.path.join(REPO, g))))
    return out


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def parser_tree():
    """{(group, action_or_None): set(option strings)} for every command of the real parser."""
    import argparse
    top, _table = cli._build()
    tree = {}

    def subparsers_of(p):
        for a in p._actions:
            if isinstance(a, argparse._SubParsersAction):
                return a
        return None

    def opts(p):
        return {o for a in p._actions for o in a.option_strings}

    groups = subparsers_of(top)
    for gname, gp in groups.choices.items():
        sub = subparsers_of(gp)
        if sub is None:
            tree[(gname, None)] = opts(gp)
        else:
            for aname, ap in sub.choices.items():
                tree[(gname, aname)] = opts(ap)
    return tree


def command_mentions(text):
    """Yield (command tokens, flags) for every `JS ...` / `python3 scripts/jobsearch.py ...` found in an inline code span or a code line."""
    spans = re.findall(r"`([^`\n]+)`", text)
    spans += [ln.strip() for ln in text.splitlines() if re.match(r"\s*(JS|J|python3 scripts/jobsearch\.py) ", ln)]
    for span in spans:
        for m in re.finditer(r"(?:(?<![\w-])(?:JS|J)|python3 scripts/jobsearch\.py)\s+((?:--workspace\s+\S+\s+|--offline\s+)*)([a-z][a-z-]*(?:\s+[a-z][a-z-]*)?)([^`]*)", span):
            words = m.group(2).split()
            rest = m.group(3)
            # a trailing word that is plain prose, not an action ("JS preflight and ...") is handled by the caller
            flags = re.findall(r"(?<![\w-])(--[a-z][a-z-]*)", rest.split(" | ")[0].split("&&")[0])
            yield words, flags, span


class CommandMentions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tree = parser_tree()
        cls.groups = {g for g, _a in cls.tree}

    def resolve(self, words):
        """The (group, action) key a mention refers to, or None when the first word is not a group at all."""
        group = words[0]
        if group not in self.groups:
            return None
        if (group, None) in self.tree:
            return (group, None)
        if len(words) > 1 and (group, words[1]) in self.tree:
            return (group, words[1])
        return ("?", group) if len(words) > 1 else (group, "")

    def test_commands_and_flags_exist(self):
        problems = []
        seen = 0
        for path in doc_files():
            rel = os.path.relpath(path, REPO)
            for words, flags, span in command_mentions(read(path)):
                group = words[0]
                optional = any(group == g and (a is None or (len(words) > 1 and words[1] == a)) for g, a in OPTIONAL_COMMANDS)
                if group not in self.groups:
                    if optional or group in {g for g, _a in OPTIONAL_COMMANDS}:
                        continue
                    problems.append("%s: unknown command group %r in `%s`" % (rel, group, span))
                    continue
                if len(words) > 1 and (group, words[1]) in OPTIONAL_COMMANDS and (group, words[1]) not in self.tree:
                    continue
                key = self.resolve(words)
                if key is None or key not in self.tree:
                    if any(key and key[0] == g and (a is None or key[1] == a) for g, a in OPTIONAL_COMMANDS):
                        continue
                    # "JS config" followed by prose is not a command mention; only complain when an action word is clearly wrong
                    if len(words) > 1 and (group, None) not in self.tree and not any(k[0] == group and k[1] == words[1] for k in self.tree):
                        actions = sorted(a for g, a in self.tree if g == group)
                        problems.append("%s: `%s %s` is not a command (actions: %s) in `%s`" % (rel, group, words[1], ", ".join(actions), span))
                    continue
                seen += 1
                known = self.tree[key] | GLOBAL_FLAGS
                for f in flags:
                    if f not in known:
                        problems.append("%s: %s has no flag %s in `%s`" % (rel, " ".join(w for w in key if w), f, span))
        self.assertGreater(seen, 40, "the scan found too few command mentions to be meaningful")
        self.assertEqual(problems, [], "\n" + "\n".join(problems))

    def test_every_documented_group_is_known_to_cli_md(self):
        """docs/CLI.md is the contract: every command group of the parser is mentioned there."""
        text = read(os.path.join(REPO, "docs", "CLI.md"))
        missing = [g for g in sorted(self.groups) if g not in OPTIONAL_COMMANDS and not re.search(r"`(JS )?%s\b" % re.escape(g), text)]
        self.assertEqual(missing, [], "command groups missing from docs/CLI.md: %s" % missing)


class SkipCodes(unittest.TestCase):
    def test_every_mentioned_skip_code_exists(self):
        known = set(rules.SKIP_CODES)
        problems = []
        for path in doc_files():
            for code in set(re.findall(r"\bSKIPPED_[A-Z][A-Z_]*[A-Z]\b", read(path))):
                if code not in known:
                    problems.append("%s: %s" % (os.path.relpath(path, REPO), code))
        self.assertEqual(problems, [], "unknown skip codes: %s" % problems)

    def test_skip_codes_in_the_spec_are_complete(self):
        spec = read(os.path.join(REPO, "docs", "BUILD-SPEC.md"))
        block = spec.split("## 4.", 1)[1].split("`rules evaluate` input", 1)[0]
        self.assertEqual(sorted(set(re.findall(r"SKIPPED_[A-Z_]+", block))), sorted(rules.SKIP_CODES))


class FilePaths(unittest.TestCase):
    def test_mentioned_repo_files_exist(self):
        problems = []
        pat = re.compile(r"`((?:\.claude|references|docs|scripts|registry|config|tests|\.github)/[A-Za-z0-9_./-]+)`")
        for path in doc_files():
            text = read(path)
            for p in set(pat.findall(text)):
                if NOT_REPO_FILES.search(p) or p.endswith("/"):
                    continue
                if not os.path.exists(os.path.join(REPO, p)):
                    problems.append("%s: %s" % (os.path.relpath(path, REPO), p))
            for target in re.findall(r"\]\(((?!https?:|#|mailto:)[^)\s]+)\)", text):
                target = target.split("#")[0]
                if target and not os.path.exists(os.path.normpath(os.path.join(os.path.dirname(path), target))):
                    problems.append("%s: link %s" % (os.path.relpath(path, REPO), target))
        self.assertEqual(problems, [], "missing files: %s" % problems)

    def test_skills_and_agents_have_front_matter(self):
        for path in glob.glob(os.path.join(REPO, ".claude", "skills", "*", "SKILL.md")) + glob.glob(os.path.join(REPO, ".claude", "agents", "*.md")):
            head = read(path).split("---")[1]
            self.assertRegex(head, r"(?m)^name: \S+", path)
            self.assertRegex(head, r"(?m)^description: ", path)


def agent_tools(path):
    m = re.search(r"(?m)^tools: (.+)$", read(path))
    return [t.strip() for t in m.group(1).split(",")] if m else []


class AgentsAndSettings(unittest.TestCase):
    def test_agent_tools_cover_what_the_steps_name(self):
        problems = []
        for path in sorted(glob.glob(os.path.join(REPO, ".claude", "agents", "*.md"))):
            text = read(path)
            body = text.split("---", 2)[2]
            tools = set(agent_tools(path))
            self.assertTrue(tools, path)
            for name in set(re.findall(r"\bmcp__[A-Za-z0-9_-]+", body)):
                if name not in tools and "denied" not in body:
                    problems.append("%s names %s but does not list it in tools:" % (os.path.basename(path), name))
            for name in ("WebSearch", "WebFetch", "ToolSearch"):
                if re.search(r"(?<![\w`])`?%s`?(?![\w])" % name, body) and name not in tools:
                    problems.append("%s mentions %s but does not list it in tools:" % (os.path.basename(path), name))
            if "JS " in body and "Bash" not in tools:
                problems.append("%s runs JS commands but has no Bash tool" % os.path.basename(path))
        self.assertEqual(problems, [], problems)

    def test_settings_allow_what_agents_use_and_deny_gmail_writes(self):
        with open(os.path.join(REPO, ".claude", "settings.json"), encoding="utf-8") as fh:
            perms = json.load(fh)["permissions"]
        allow, deny = set(perms["allow"]), set(perms["deny"])
        needed = set()
        for path in glob.glob(os.path.join(REPO, ".claude", "agents", "*.md")):
            needed |= {t for t in agent_tools(path) if t.startswith("mcp__") or t in ("WebSearch", "WebFetch", "ToolSearch")}
        self.assertEqual(sorted(needed - allow), [], "tools used by agents but not allowed: they would prompt on every call")
        self.assertIn("Bash(python3 scripts/jobsearch.py:*)", allow)
        for tool in ("create_draft", "update_draft", "send_message", "reply", "forward"):
            self.assertIn("mcp__claude_ai_Gmail__" + tool, deny)
        self.assertEqual(sorted(allow & deny), [])
        self.assertEqual([t for t in allow if "Gmail" in t and not re.search(r"search_threads|get_thread|list_|get_", t)], [], "Gmail may only be read")


class OrchestratorToolLoad(unittest.TestCase):
    def test_browser_tools_loaded_by_the_orchestrator_are_allowed(self):
        with open(os.path.join(REPO, ".claude", "settings.json"), encoding="utf-8") as fh:
            allow = set(json.load(fh)["permissions"]["allow"])
        text = read(os.path.join(REPO, "references", "orchestrator.md"))
        m = re.search(r"`select:([^`]+)`", text)
        self.assertTrue(m)
        wanted = {t.strip() for t in m.group(1).split(",")}
        self.assertEqual(sorted(wanted - allow), [])


if __name__ == "__main__":
    unittest.main()
