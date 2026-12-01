import contextlib
import io
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import yaml

from sanshainconan.cli import main
from sanshainconan.client import SanshainClient, git_head, resolve_origin
from sanshainconan.integration import Sanshain

PROVIDE_OK = {"version": "1.2.0", "stability": "snapshot", "content_hash": "sha256:abc", "changes": {}}


class TestResolveOrigin(unittest.TestCase):
    def test_nothing_known_is_empty(self) -> None:
        self.assertEqual(resolve_origin(env={}), {})

    def test_explicit_beats_environment_beats_runner(self) -> None:
        env = {
            "SANSHAIN_BUILD_URL": "https://ci/env",
            "SANSHAIN_CHANGE_URL": "https://git/env",
            "SANSHAIN_TICKETS": "ENV-1",
            "SANSHAIN_NOTE": "env",
            "BUILD_URL": "https://jenkins/7",
        }
        self.assertEqual(
            resolve_origin(" https://ci/opt ", "https://git/opt", "A-1, A-2 ,A-1,", " opt ", env=env),
            {
                "build_url": "https://ci/opt",
                "change_url": "https://git/opt",
                "tickets": ["A-1", "A-2"],
                "note": "opt",
            },
        )
        self.assertEqual(
            resolve_origin(env=env),
            {
                "build_url": "https://ci/env",
                "change_url": "https://git/env",
                "tickets": ["ENV-1"],
                "note": "env",
            },
        )

    def test_runners(self) -> None:
        self.assertEqual(
            resolve_origin(
                env={
                    "GITHUB_SERVER_URL": "https://github.com",
                    "GITHUB_REPOSITORY": "acme/orders",
                    "GITHUB_RUN_ID": "123",
                    "GITHUB_REF": "refs/pull/42/merge",
                }
            ),
            {
                "build_url": "https://github.com/acme/orders/actions/runs/123",
                "change_url": "https://github.com/acme/orders/pull/42",
            },
        )
        self.assertEqual(
            resolve_origin(
                env={
                    "CI_JOB_URL": "https://gitlab/acme/orders/-/jobs/7",
                    "CI_MERGE_REQUEST_PROJECT_URL": "https://gitlab/acme/orders",
                    "CI_MERGE_REQUEST_IID": "12",
                }
            ),
            {
                "build_url": "https://gitlab/acme/orders/-/jobs/7",
                "change_url": "https://gitlab/acme/orders/-/merge_requests/12",
            },
        )
        self.assertEqual(
            resolve_origin(
                env={"BUILD_URL": "https://jenkins/job/7/", "CHANGE_URL": "https://bitbucket/pr/5"}
            ),
            {"build_url": "https://jenkins/job/7/", "change_url": "https://bitbucket/pr/5"},
        )
        self.assertEqual(
            resolve_origin(
                env={
                    "GITHUB_SERVER_URL": "https://github.com",
                    "GITHUB_REPOSITORY": "a/b",
                    "GITHUB_REF": "refs/heads/main",
                }
            ),
            {},
        )


class TestProvideCarriesOrigin(unittest.TestCase):
    @mock.patch("requests.post")
    def test_every_provide_merges_the_origin(self, mock_post: mock.MagicMock) -> None:
        resp = mock.Mock(status_code=202, text="", headers={})
        resp.json.return_value = PROVIDE_OK
        mock_post.return_value = resp
        client = SanshainClient("http://localhost:8080")
        origin = {"tickets": ["ORD-7"], "note": "why"}
        for call in (client.provide, client.provide_asyncapi, client.provide_proto):
            call("svc", "x", "snapshot", origin=origin)
            payload = mock_post.call_args[1]["json"]
            self.assertEqual(payload["tickets"], ["ORD-7"])
            self.assertEqual(payload["note"], "why")
            self.assertNotIn("build_url", payload)


class TestOldServerRefusingTheOrigin(unittest.TestCase):
    @mock.patch("requests.post")
    def test_repeats_the_provide_without_the_origin(self, mock_post: mock.MagicMock) -> None:
        refused = mock.Mock(status_code=422, headers={})
        refused.text = "Failed to deserialize the JSON body into the target type: unknown field `note`"
        ok = mock.Mock(status_code=202, text="", headers={})
        ok.json.return_value = PROVIDE_OK
        mock_post.side_effect = [refused, ok]
        client = SanshainClient("http://localhost:8080")
        with mock.patch("sys.stderr"):
            res = client.provide("svc", "x", "snapshot", origin={"note": "why"})
        self.assertEqual(res["version"], "1.2.0")
        self.assertEqual(mock_post.call_count, 2)
        self.assertEqual(mock_post.call_args_list[0][1]["json"]["note"], "why")
        self.assertNotIn("note", mock_post.call_args_list[1][1]["json"])


class TestResolveBranch(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.repo)
        os.makedirs(os.path.join(self.repo, ".git"))
        self._write(".git/HEAD", "ref: refs/heads/feature/from-git\n")

    def _write(self, name: str, text: str) -> None:
        with open(os.path.join(self.repo, name), "w", encoding="utf-8") as f:
            f.write(text)

    def test_option_beats_environment_beats_runner_beats_git(self) -> None:
        env = {"SANSHAIN_BRANCH": "env", "GITHUB_REF_NAME": "runner"}
        self.assertEqual(resolve_origin(env=env, branch=" opt ", directory=self.repo)["git_branch"], "opt")
        self.assertEqual(resolve_origin(env=env, directory=self.repo)["git_branch"], "env")
        self.assertEqual(
            resolve_origin(env={"GITHUB_REF_NAME": "runner"}, directory=self.repo)["git_branch"], "runner"
        )
        self.assertEqual(resolve_origin(env={}, directory=self.repo), {"git_branch": "feature/from-git"})

    def test_git_is_read_only_with_a_directory(self) -> None:
        self.assertEqual(resolve_origin(env={}), {})

    def test_runner_branches(self) -> None:
        cases = [
            ({"GITHUB_HEAD_REF": "pr-src", "GITHUB_REF_NAME": "42/merge"}, "pr-src"),
            ({"GITHUB_HEAD_REF": " ", "GITHUB_REF_NAME": "main"}, "main"),
            (
                {"CI_MERGE_REQUEST_SOURCE_BRANCH_NAME": "mr-src", "CI_COMMIT_REF_NAME": "refs"},
                "mr-src",
            ),
            ({"CI_COMMIT_REF_NAME": "develop"}, "develop"),
            ({"CHANGE_BRANCH": "PR-src", "BRANCH_NAME": "PR-7"}, "PR-src"),
            ({"BRANCH_NAME": "release/1"}, "release/1"),
        ]
        for env, expected in cases:
            with self.subTest(env=env):
                self.assertEqual(resolve_origin(env=env), {"git_branch": expected})

    def test_target_branch_comes_from_the_runner_alone(self) -> None:
        for name in ("GITHUB_BASE_REF", "CI_MERGE_REQUEST_TARGET_BRANCH_NAME", "CHANGE_TARGET"):
            with self.subTest(name=name):
                origin = resolve_origin(env={name: " main "}, branch="topic")
                self.assertEqual(origin, {"git_branch": "topic", "git_target_branch": "main"})
        self.assertNotIn("git_target_branch", resolve_origin(env={}, directory=self.repo))


class TestGitHead(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)

    def _write(self, name: str, content: str | bytes) -> str:
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(content.encode("utf-8") if isinstance(content, str) else content)
        return path

    def test_walks_up_to_the_repository(self) -> None:
        self._write("repo/.git/HEAD", "ref: refs/heads/main\n")
        project = os.path.join(self.root, "repo", "services", "orders")
        os.makedirs(project)
        self.assertEqual(git_head(project), "main")

    def test_a_git_file_names_the_git_directory_relative_to_the_work_tree(self) -> None:
        self._write("main/.git/worktrees/wt/HEAD", "ref: refs/heads/linked\n")
        self._write("wt/.git", "gitdir: ../main/.git/worktrees/wt\n")
        self.assertEqual(git_head(os.path.join(self.root, "wt")), "linked")

    def test_a_git_file_with_an_absolute_path(self) -> None:
        self._write("modules/sub/HEAD", "ref: refs/heads/sub-branch")
        self._write("sub/.git", f"gitdir: {os.path.join(self.root, 'modules', 'sub')}")
        self.assertEqual(git_head(os.path.join(self.root, "sub")), "sub-branch")

    def test_no_branch_gives_none(self) -> None:
        cases: dict[str, tuple[str, str | bytes]] = {
            "detached": ("d/.git/HEAD", "0123456789abcdef0123456789abcdef01234567\n"),
            "empty name": ("e/.git/HEAD", "ref: refs/heads/   \n"),
            "empty head": ("h/.git/HEAD", ""),
            "not a branch": ("t/.git/HEAD", "ref: refs/tags/v1\n"),
            "not utf-8": ("u/.git/HEAD", b"ref: refs/heads/\xff\xfe\n"),
            "git file without gitdir": ("f/.git", "something else\n"),
            "gitdir that is not there": ("g/.git", "gitdir: ../nowhere\n"),
        }
        for label, (name, content) in cases.items():
            with self.subTest(label):
                self._write(name, content)
                self.assertIsNone(git_head(os.path.join(self.root, name.split("/")[0])))

    def test_outside_a_repository_gives_none(self) -> None:
        with (
            mock.patch("os.path.isdir", return_value=False),
            mock.patch("os.path.isfile", return_value=False),
        ):
            self.assertIsNone(git_head(self.root))

    def test_a_path_the_system_refuses_gives_none(self) -> None:
        self._write("n/.git", "gitdir: bad\0path\n")
        self.assertIsNone(git_head(os.path.join(self.root, "n")))


class TestCommandAndHelperSendTheBranch(unittest.TestCase):
    def setUp(self) -> None:
        self.repo = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.repo)
        os.makedirs(os.path.join(self.repo, ".git"))
        with open(os.path.join(self.repo, ".git", "HEAD"), "w", encoding="utf-8") as f:
            f.write("ref: refs/heads/from-git\n")
        self.project = os.path.join(self.repo, "orders")
        os.makedirs(self.project)
        self.config_file = os.path.join(self.project, "sanshain.yaml")
        with open(self.config_file, "w", encoding="utf-8") as f:
            yaml.dump(
                {
                    "sanshainUrl": "http://localhost:8080",
                    "serviceName": "orders",
                    "provide": {"file": "api.yaml"},
                },
                f,
            )
        with open(os.path.join(self.project, "api.yaml"), "w", encoding="utf-8") as f:
            f.write("openapi: 3.0.0\n")

    def _provide(self, argv: list[str], env: dict[str, str], cwd: str | None = None) -> dict[str, object]:
        client = mock.Mock()
        client.provide.return_value = PROVIDE_OK
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch("sanshainconan.cli.SanshainClient", return_value=client):
                with mock.patch(
                    "sys.argv", ["sanshain-conan", "--config", self.config_file, *argv, "provide"]
                ):
                    with contextlib.redirect_stdout(io.StringIO()):
                        previous = os.getcwd()
                        os.chdir(cwd or self.project)
                        try:
                            main()
                        finally:
                            os.chdir(previous)
        origin: dict[str, object] = client.provide.call_args[1]["origin"]
        return origin

    def test_the_command_reads_the_option_the_variable_and_the_git_head(self) -> None:
        self.assertEqual(
            self._provide(["--branch", "opt"], {"SANSHAIN_BRANCH": "env"}), {"git_branch": "opt"}
        )
        self.assertEqual(self._provide([], {"SANSHAIN_BRANCH": "env"}), {"git_branch": "env"})
        self.assertEqual(self._provide([], {}), {"git_branch": "from-git"})

    def test_the_command_reads_the_git_head_where_it_runs(self) -> None:
        outside = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, outside, True)
        self.assertEqual(self._provide([], {}, cwd=outside), {})

    def test_the_helper_reads_the_git_head_of_the_config_folder(self) -> None:
        conanfile = SimpleNamespace(
            export_sources_folder=self.project,
            recipe_folder=self.project,
            source_folder=self.project,
            output=mock.Mock(),
        )
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(Sanshain(conanfile).origin, {"git_branch": "from-git"})


class TestOldServerRefusingTheBranch(unittest.TestCase):
    @mock.patch("requests.post")
    def test_repeats_the_provide_without_only_the_branches(self, mock_post: mock.MagicMock) -> None:
        refused = mock.Mock(status_code=422, headers={})
        refused.text = (
            "Failed to deserialize the JSON body into the target type: unknown field `git_branch`, "
            "expected one of `build_url`, `change_url`, `tickets`, `note`"
        )
        ok = mock.Mock(status_code=202, text="", headers={})
        ok.json.return_value = PROVIDE_OK
        mock_post.side_effect = [refused, ok]
        origin = {"note": "why", "git_branch": "topic", "git_target_branch": "main"}
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            SanshainClient("http://localhost:8080").provide("svc", "x", "snapshot", origin=origin)
        self.assertEqual(mock_post.call_count, 2)
        self.assertEqual(mock_post.call_args_list[0][1]["json"]["git_branch"], "topic")
        second = mock_post.call_args_list[1][1]["json"]
        self.assertEqual(second["note"], "why")
        self.assertNotIn("git_branch", second)
        self.assertNotIn("git_target_branch", second)
        self.assertEqual(
            stderr.getvalue(),
            "⚠ Sanshain Service before 2.18.0 does not take the git branch; providing without it\n",
        )

    @mock.patch("requests.post")
    def test_a_service_refusing_the_origin_gets_no_branch_either(self, mock_post: mock.MagicMock) -> None:
        refused = mock.Mock(status_code=422, headers={})
        refused.text = "unknown field `note`"
        ok = mock.Mock(status_code=202, text="", headers={})
        ok.json.return_value = PROVIDE_OK
        mock_post.side_effect = [refused, ok]
        with mock.patch("sys.stderr"):
            SanshainClient("http://localhost:8080").provide(
                "svc", "x", "snapshot", origin={"note": "why", "git_target_branch": "main"}
            )
        second = mock_post.call_args_list[1][1]["json"]
        self.assertNotIn("note", second)
        self.assertNotIn("git_target_branch", second)


if __name__ == "__main__":
    unittest.main()
