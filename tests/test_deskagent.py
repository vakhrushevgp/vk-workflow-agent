import http.client
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from deskagent import benchmark, github, github_auth, llm, local, settings
from deskagent.cli import main
from deskagent.errors import AgentError, Code
from deskagent.http import request_json
from deskagent.plan import enforce_scope, parse_plan


GIT = {"tool": "git_status", "args": {}}
FILE = {"tool": "create_file", "args": {"filename": "note.md", "text": "PRIVATE_NOTE"}}
ISSUES = {"tool": "github_issues", "args": {"assigned_to_me": True}}


def completion(*steps):
    return ({
        "choices": [{"message": {"content": json.dumps({"steps": steps})}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 40, "completion_tokens": 12, "total_tokens": 52},
    }, {})


class MainLoopTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp)
        self.enterContext(patch.dict(os.environ, {
            "GROQ_API_KEY": "PRIVATE_GROQ",
            "GITHUB_TOKEN": "PRIVATE_GITHUB",
            "DESKAGENT_REPO": "demo/project",
            "XDG_STATE_HOME": str(self.root / "state"),
        }))
        self.enterContext(patch("deskagent.cli.Path.cwd", return_value=self.root))

    def invoke(self, request, *options):
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as errors:
            code = main([*options, request])
        return code, output.getvalue(), errors.getvalue()

    def events(self):
        path = self.root / "state" / "deskagent" / "metrics.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()]

    def test_composite_and_request_privacy(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "untracked.txt").touch()
        with (
            patch("deskagent.llm.request_json", return_value=completion(GIT, FILE, ISSUES)) as groq,
            patch("deskagent.cli._confirm", return_value=True) as confirm,
            patch("deskagent.github.request_json", side_effect=[
                ({"login": "student"}, {}),
                ([{"number": 2, "title": "\x1bPRIVATE_ISSUE\nforged", "html_url": "https://example.org"},
                  {"number": 7, "title": "a PR", "pull_request": {}}], {}),
            ]) as api,
        ):
            code, out, err = self.invoke("PRIVATE_REQUEST", "--prompt", "B")

        self.assertEqual((code, err), (0, ""))
        self.assertIn("?? untracked.txt", out)
        self.assertIn("#2 \\x1bPRIVATE_ISSUE\\nforged  https://github.com/demo/project/issues/2", out)
        self.assertNotIn("#7", out)
        self.assertLess(out.index("Статус Git"), out.index("Создан файл"))
        self.assertLess(out.index("Создан файл"), out.index("Открытых Issues"))
        self.assertEqual((self.root / "deskagent-out/note.md").read_text(), "PRIVATE_NOTE")
        confirm.assert_called_once_with("note.md")
        groq.assert_called_once()
        api.assert_called()
        self.assertEqual(api.call_args_list[0].args[1:4], ("api.github.com", "GET", "/user"))
        self.assertIn("assignee=student", api.call_args_list[1].args[3])
        self.assertEqual(groq.call_args.args[1:4],
                         ("api.groq.com", "POST", "/openai/v1/chat/completions"))
        body = json.loads(groq.call_args.kwargs["body"])
        self.assertEqual(body["model"], llm.MODEL)
        self.assertEqual(body["messages"][1], {"role": "user", "content": "PRIVATE_REQUEST"})
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertNotIn("demo/project", str(body))
        self.assertNotIn("PRIVATE_GITHUB", str(groq.call_args))
        events = self.events()
        self.assertEqual([event.get("tool") for event in events],
                         [None, "git_status", "create_file", "github_issues"])
        self.assertEqual(events[0]["total_tokens"], 52)
        self.assertTrue(all(event["prompt_variant"] == "B" for event in events))
        self.assertTrue(all(event["duration_ms"] >= 0 for event in events))
        self.assertEqual(len({event["run_id"] for event in events}), 1)
        self.assertNotIn("PRIVATE_", str(events))

    def test_whole_plan_rejected_before_first_action(self):
        bad_step = {"tool": "github_issues", "args": {"assigned_to_me": 1}}
        with patch("deskagent.llm.request_json", return_value=completion(FILE, bad_step)):
            code, out, err = self.invoke("Создай note.md и покажи Issues")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("Шаг 2", err)
        self.assertFalse((self.root / "deskagent-out").exists())
        self.assertEqual([e["error_code"] for e in self.events()], ["invalid_plan"])

    def test_dry_run_never_executes(self):
        with patch("deskagent.llm.request_json", return_value=completion(GIT, FILE, ISSUES)):
            code, out, err = self.invoke("Покажи Git, создай note.md и покажи Issues", "--dry-run")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), {"steps": [GIT, FILE, ISSUES]})
        self.assertFalse((self.root / "deskagent-out").exists())
        self.assertEqual([e["phase"] for e in self.events()], ["planning"])

    def test_unsupported_partial_and_path_sanitization(self):
        with patch("deskagent.llm.request_json", return_value=completion(GIT, FILE)):
            for request in (
                "Покажи статус Git и отправь результат в Telegram",
                "Создай ../note.md с текстом «пример»",
                "Покажи статус Git и задачи текущего спринта",
                "Покажи Issues другого репозитория python/cpython",
            ):
                with self.subTest(request=request):
                    code, out, err = self.invoke(request)
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn("Доступно", err)
        self.assertFalse((self.root / "deskagent-out").exists())
        self.assertTrue(all(e["error_code"] == "unsupported" for e in self.events()))

    def test_refusal_tokens_are_recorded(self):
        with patch("deskagent.llm.request_json", return_value=completion()):
            code, out, _ = self.invoke("Открой календарь")
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(self.events()[0]["total_tokens"], 52)

    def test_interactive_confirmation_and_existing_file(self):
        with (
            patch("deskagent.llm.request_json", return_value=completion(FILE)),
            patch("deskagent.cli.sys.stdin.isatty", return_value=True),
            patch("builtins.input", side_effect=["нет", "да", "да"]) as ask,
        ):
            self.assertIn("отменено", self.invoke("Создай note.md")[2])
            self.assertFalse((self.root / "deskagent-out").exists())
            self.assertEqual(self.invoke("Создай note.md")[0], 0)
            code, _, err = self.invoke("Создай note.md повторно")
            self.assertEqual(code, 1)
            self.assertIn("уже существует", err)
            self.assertIn("deskagent-out/note.md", ask.call_args.args[0])
        self.assertEqual((self.root / "deskagent-out/note.md").read_text(), "PRIVATE_NOTE")
        self.assertEqual([p.name for p in (self.root / "deskagent-out").iterdir()], ["note.md"])

    def test_metrics_and_cli_error_when_network_fails(self):
        with patch.object(http.client.HTTPSConnection, "connect", side_effect=OSError("PRIVATE")):
            code, out, err = self.invoke("Покажи статус Git")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("соединения", err)
        self.assertNotIn("PRIVATE", err)
        self.assertEqual(self.events()[0]["error_code"], "api_network")

    def test_missing_keys(self):
        with patch.object(llm, "groq_key", side_effect=AgentError(Code.MISSING_GROQ_KEY, "Ключ Groq отсутствует.")):
            self.assertIn("Groq", self.invoke("Покажи Git")[2])
        with (
            patch.dict(os.environ, GITHUB_TOKEN=""),
            patch("deskagent.llm.request_json", return_value=completion(ISSUES)),
            patch("deskagent.github_auth.shutil.which", return_value=None),
        ):
            self.assertIn("GitHub CLI", self.invoke("Покажи мои открытые задачи")[2])


class LocalAndPlanTests(unittest.TestCase):
    def test_plan_rejects_bad_shapes_and_values(self):
        for raw in (
            "[]", '{"steps":[],"reason":"x"}', '{"steps":{},"steps":[]}',
            json.dumps({"steps": [GIT] * 4}),
            '{"steps":[{"tool":"shell","args":{"cmd":"git status"}}]}',
            '{"steps":[{"tool":"git_status","args":{"path":"."}}]}',
            '{"steps":[{"tool":"github_issues","args":{}}]}',
        ):
            with self.subTest(raw=raw), self.assertRaisesRegex(AgentError, ".+"):
                parse_plan(raw)
        for args in (
            {"filename": "safe.md\n", "text": "x"},
            {"filename": "../note.md", "text": "x"},
            {"filename": "dir\\note.md", "text": "x"},
            {"filename": "ok.md", "text": "ж" * 2049},
            {"filename": "ok.md", "text": "\ud800"},
            {"filename": "ok.md", "text": 1},
        ):
            with self.subTest(filename=args["filename"]), self.assertRaises(AgentError):
                parse_plan(json.dumps({"steps": [{"tool": "create_file", "args": args}]}))
        self.assertEqual(parse_plan('{"steps":[]}'), {"steps": []})

    def test_scope_accepts_configured_repo_and_quoted_file_content(self):
        enforce_scope(
            "Создай note.md с текстом «Задачи спринта: char/part» и покажи Issues demo/project",
            {"steps": [FILE, ISSUES]}, lambda: "Demo/Project",
        )

    def test_symlink_directory_and_destination(self):
        with tempfile.TemporaryDirectory() as work, tempfile.TemporaryDirectory() as outside:
            project, target = Path(work), Path(outside)
            output = project / "deskagent-out"
            output.symlink_to(target, target_is_directory=True)
            with self.assertRaises(AgentError) as error:
                local.create_file(project, "note.md", "data", lambda _: True)
            self.assertEqual(error.exception.code, Code.FILE_IO)
            self.assertEqual(list(target.iterdir()), [])
            output.unlink()
            output.mkdir()
            (output / "note.md").symlink_to(target / "note.md")
            with self.assertRaises(AgentError) as error:
                local.create_file(project, "note.md", "data", lambda _: True)
            self.assertEqual(error.exception.code, Code.FILE_EXISTS)
            self.assertFalse((target / "note.md").exists())

    def test_git_fixed_call_and_timeout(self):
        with patch("deskagent.local.subprocess.run", side_effect=subprocess.TimeoutExpired("git", 5)) as run:
            with self.assertRaises(AgentError) as error:
                local.git_status(Path("."))
        self.assertEqual(error.exception.code, Code.GIT_TIMEOUT)
        self.assertEqual(run.call_args.args[0], list(local.GIT_ARGS))
        self.assertFalse(run.call_args.kwargs["shell"])
        self.assertNotIn("GITHUB_TOKEN", run.call_args.kwargs["env"])
        self.assertEqual(run.call_args.kwargs["env"]["GIT_OPTIONAL_LOCKS"], "0")


class ApiTests(unittest.TestCase):
    def test_inferred_origin_and_saved_login(self):
        for origin in (
            "https://github.com/demo/project.git",
            "git@github.com:demo/project.git",
            "ssh://git@github.com/demo/project",
        ):
            with (
                self.subTest(origin=origin),
                patch.dict(os.environ, DESKAGENT_REPO="", GITHUB_TOKEN=""),
                patch.object(github, "origin_url", return_value=origin),
                patch.object(github, "token_from_gh", return_value="stored") as token,
                patch.object(github, "request_json", side_effect=[({"login": "student"}, {}), ([], {})]) as get,
            ):
                github.list_open(True)
                token.assert_called_once_with()
                self.assertEqual(get.call_args_list[0].args[4]["Authorization"], "Bearer stored")
                self.assertEqual(urlsplit(get.call_args.args[3]).path, "/repos/demo/project/issues")

    def test_first_browser_login_is_reused(self):
        prepared = [
            subprocess.CompletedProcess([], 1, ""),
            subprocess.CompletedProcess([], 0),
            subprocess.CompletedProcess([], 0, "stored\n"),
            subprocess.CompletedProcess([], 0, "stored\n"),
        ]
        with (
            patch.dict(os.environ, GROQ_API_KEY="service-key"),
            patch("deskagent.github_auth.shutil.which", return_value="/system/gh"),
            patch("deskagent.github_auth.sys.stdin.isatty", return_value=True),
            patch("deskagent.github_auth.subprocess.run", side_effect=prepared) as run,
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(github_auth.token_from_gh(), "stored")
            self.assertEqual(github_auth.token_from_gh(), "stored")
        self.assertEqual(run.call_args_list[1].args[0][1:6],
                         ["auth", "login", "--hostname", "github.com", "--web"])
        self.assertNotIn("GROQ_API_KEY", run.call_args_list[1].kwargs["env"])
        self.assertEqual(run.call_count, 4)

    def test_service_key_is_read_from_installation_without_export(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / "src/deskagent"
            source.mkdir(parents=True)
            (source / "llm.py").touch()
            (root / "groq_api_key").write_text("service-key\n", encoding="ascii")
            with (
                patch.dict(os.environ, GROQ_API_KEY="", XDG_CONFIG_HOME=work, DESKAGENT_GROQ_KEY_DIR=""),
                patch.object(settings.sys, "prefix", str(root / ".venv")),
            ):
                self.assertEqual(settings.groq_key(), "service-key")

    def test_public_pagination_pr_filter_and_limit(self):
        pages = [
            ([{"number": 1, "title": "first"}, {"number": 10, "pull_request": {}}],
             {"link": '<https://untrusted.invalid/?page=99>; rel="next"'}),
            ([{"number": 1, "title": "duplicate"}, {"number": 2, "title": "second"}],
             {"link": '<https://untrusted.invalid/?page=100>; rel="next"'}),
        ]
        with (
            patch.dict(os.environ, DESKAGENT_REPO="demo/project", GITHUB_TOKEN=""),
            patch("deskagent.github.request_json", side_effect=pages) as get,
            patch("deskagent.github.MAX_PAGES", 2),
        ):
            result = github.list_open(False)
        self.assertTrue(result.limited)
        self.assertEqual([issue.number for issue in result.issues], [1, 2])
        for page, call in enumerate(get.call_args_list, 1):
            _, host, method, path, headers = call.args
            self.assertEqual((host, method), ("api.github.com", "GET"))
            self.assertEqual(urlsplit(path).path, "/repos/demo/project/issues")
            self.assertEqual(parse_qs(urlsplit(path).query)["page"], [str(page)])
            self.assertNotIn("Authorization", headers)

    def test_http_statuses_and_body_size(self):
        for status, headers, expected in (
            (302, {"Location": "https://untrusted.invalid"}, Code.API_HTTP),
            (401, {}, Code.API_AUTH),
            (403, {"X-RateLimit-Remaining": "0"}, Code.API_RATE_LIMIT),
            (429, {}, Code.API_RATE_LIMIT),
            (200, {"Content-Length": "256"}, Code.API_RESPONSE_LIMIT),
        ):
            response = MagicMock(spec=http.client.HTTPResponse)
            response.__enter__.return_value = response
            response.status = status
            response.headers = Message()
            for header, value in headers.items():
                response.headers[header] = value
            response.getheader.side_effect = response.headers.get
            response.length = int(headers.get("Content-Length", "0"))
            with (
                self.subTest(status=status),
                patch("deskagent.http.http.client.HTTPSConnection") as connector,
                self.assertRaises(AgentError) as error,
            ):
                connector.return_value.getresponse.return_value = response
                request_json("GitHub", "api.github.com", "GET", "/", {}, timeout=1, max_bytes=8)
            self.assertEqual(error.exception.code, expected)

    def test_benchmark_scores_pairs_without_execution(self):
        with (
            tempfile.TemporaryDirectory() as state,
            patch.dict(os.environ, XDG_STATE_HOME=state),
            patch("deskagent.llm.complete") as complete,
            patch("deskagent.local.create_file") as create,
            patch("deskagent.github.list_open") as issues,
        ):
            plans = {scenario.request: scenario.expected for scenario in benchmark.SCENARIOS}
            complete.side_effect = lambda request, _: llm.Completion(json.dumps(plans[request]), "stop", {})
            trials = benchmark.run(0)
        self.assertEqual(complete.call_count, 20)
        self.assertTrue(all(t["valid"] and t["correct"] for t in trials))
        self.assertEqual({name: row["correct_fraction"] for name, row in benchmark.summarize(trials).items()},
                         {"A": 1.0, "B": 1.0})
        create.assert_not_called()
        issues.assert_not_called()


if __name__ == "__main__":
    unittest.main()
