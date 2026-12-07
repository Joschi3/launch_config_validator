import json
import tempfile
import textwrap
from pathlib import Path
from unittest import mock, TestCase

import yaml

import launch_config_validator.validate_launch_config as val


class ValidatorUnitTests(TestCase):
    def test_duplicate_keys_raise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dup = Path(tmp) / "dup.yaml"
            dup.write_text("a: 1\na: 2\n", encoding="utf-8")
            with self.assertRaises(yaml.constructor.ConstructorError):
                val.load_yaml(dup)

    def test_resolve_path_substitutions_missing_pkg_resolver(self) -> None:
        dummy = Path("dummy.yaml")
        with (
            mock.patch.object(val, "get_package_share_directory", None),
            mock.patch.object(val, "get_package_prefix", None),
        ):
            resolved, issues = val.resolve_path_substitutions(
                "$(find-pkg-share demo_pkg)", dummy, isolated_ci=False
            )
        self.assertEqual("$(find-pkg-share demo_pkg)", resolved)
        self.assertFalse(issues)

    def test_resolve_path_substitutions_with_failure_and_var(self) -> None:
        def failing_resolver(_: str) -> str:
            raise RuntimeError("boom")

        dummy = Path("dummy.yaml")
        with (
            mock.patch.object(val, "get_package_share_directory", failing_resolver),
            mock.patch.object(val, "get_package_prefix", failing_resolver),
        ):
            resolved, issues = val.resolve_path_substitutions(
                "$(find-pkg-prefix badpkg)", dummy, isolated_ci=False
            )
            var_resolved, var_issues = val.resolve_path_substitutions(
                "$(find-pkg-share $(var my_pkg))", dummy, isolated_ci=False
            )

        self.assertEqual("$(find-pkg-prefix badpkg)", resolved)
        self.assertEqual(1, len(issues))
        self.assertIn("Cannot resolve package 'badpkg'", issues[0].message)
        self.assertTrue(var_resolved.startswith("$(var ..."))
        self.assertFalse(var_issues)

    def _make_fake_pkg(self, root: Path, name: str) -> Path:
        pkg_dir = root / "src" / name
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "package.xml").write_text(
            f"<package><name>{name}</name></package>", encoding="utf-8"
        )
        return pkg_dir

    def test_local_package_resolution_when_ament_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg_dir = self._make_fake_pkg(root, "demo_pkg")
            launch_dir = pkg_dir / "launch"
            cfg_dir = pkg_dir / "config"
            launch_dir.mkdir()
            cfg_dir.mkdir()
            cfg_file = cfg_dir / "params.yaml"
            cfg_file.write_text("{}", encoding="utf-8")
            launch_path = launch_dir / "main.launch.yaml"

            data = {
                "launch": [
                    {
                        "node": {
                            "pkg": "demo_pkg",
                            "exec": "demo",
                            "param": [
                                {
                                    "from": "$(find-pkg-share demo_pkg)/config/params.yaml"
                                }
                            ],
                        }
                    }
                ]
            }

            with (
                mock.patch.object(val, "get_package_share_directory", None),
                mock.patch.object(val, "get_package_prefix", None),
            ):
                issues = val.check_launch_semantics(
                    launch_path, data, isolated_ci=False
                )
            self.assertFalse(issues)

    def test_local_package_resolution_reports_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg_dir = self._make_fake_pkg(root, "demo_pkg")
            launch_dir = pkg_dir / "launch"
            launch_dir.mkdir()
            launch_path = launch_dir / "main.launch.yaml"

            data = {
                "launch": [
                    {
                        "node": {
                            "pkg": "demo_pkg",
                            "exec": "demo",
                            "param": [
                                {
                                    "from": "$(find-pkg-share demo_pkg)/config/missing.yaml"
                                }
                            ],
                        }
                    }
                ]
            }

            with (
                mock.patch.object(val, "get_package_share_directory", None),
                mock.patch.object(val, "get_package_prefix", None),
            ):
                issues = val.check_launch_semantics(
                    launch_path, data, isolated_ci=False
                )

            self.assertTrue(
                any(
                    "Parameter file does not exist" in issue.message for issue in issues
                )
            )

    def test_local_package_not_found_suppresses_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg_dir = self._make_fake_pkg(root, "demo_pkg")
            launch_dir = pkg_dir / "launch"
            launch_dir.mkdir()
            launch_path = launch_dir / "main.launch.yaml"
            data = {
                "launch": [
                    {
                        "node": {
                            "pkg": "other_pkg",
                            "exec": "demo",
                            "param": [
                                {
                                    "from": "$(find-pkg-share other_pkg)/config/missing.yaml"
                                }
                            ],
                        }
                    }
                ]
            }

            with (
                mock.patch.object(val, "get_package_share_directory", None),
                mock.patch.object(val, "get_package_prefix", None),
            ):
                issues = val.check_launch_semantics(
                    launch_path, data, isolated_ci=False
                )
            self.assertFalse(issues)

    def test_suggest_similar_path_and_missing_file_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            launch_dir = base / "launch"
            launch_dir.mkdir()
            (launch_dir / "foo_found.launch.yaml").write_text(
                "launch: []", encoding="utf-8"
            )
            main_path = launch_dir / "main.launch.yaml"
            main_path.write_text("launch: []", encoding="utf-8")

            data = {
                "launch": [
                    {"include": {"file": "foo_missing.launch.yaml"}},
                    {
                        "node": {
                            "pkg": "demo_pkg",
                            "exec": "exec",
                            "param": [{"from": "config/missing.yaml"}],
                        }
                    },
                ]
            }

            issues = val.check_launch_semantics(main_path, data, isolated_ci=False)
            self.assertTrue(any("closest match" in issue.message for issue in issues))
            self.assertTrue(
                any(
                    "Parameter file does not exist" in issue.message for issue in issues
                )
            )

            suggestion = val.suggest_similar_path(
                launch_dir / "foo_missing.launch.yaml"
            )
            self.assertEqual(launch_dir / "foo_found.launch.yaml", suggestion)

    def test_check_launch_substitutions_allows_known_names(self) -> None:
        data = {
            "launch": [
                {
                    "include": {
                        "file": "$(find-pkg-share demo)/launch/child.launch.yaml"
                    }
                },
                {
                    "node": {
                        "pkg": "demo",
                        "exec": "node",
                        "param": [{"from": "$(dirname)/cfg.yaml"}],
                    }
                },
            ]
        }
        issues = val.check_launch_substitutions(Path("main.launch.yaml"), data)
        self.assertFalse(issues)

    def test_check_config_semantics_reports_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.yaml"
            cfg.write_text(json.dumps({"a": "missing.yaml"}), encoding="utf-8")
            issues = val.check_config_semantics(
                cfg, {"a": "missing.yaml"}, isolated_ci=False
            )
            self.assertEqual(1, len(issues))
            self.assertIn("Referenced file does not exist", issues[0].message)

        issues = val.check_config_semantics(
            Path("dummy"), {"a": "$(var cfg)"}, isolated_ci=False
        )
        self.assertFalse(issues)

    def test_check_config_semantics_accepts_a_file_the_build_configures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.yaml"
            (Path(tmp) / "generated.yaml.in").write_text("a: 1\n", encoding="utf-8")
            issues = val.check_config_semantics(
                cfg, {"a": "generated.yaml"}, isolated_ci=False
            )
            self.assertFalse(issues)

    def test_classify_files_and_empty_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_dir = Path(tmp) / "config"
            config_dir.mkdir()
            empty = config_dir / "empty.yaml"
            empty.write_text("", encoding="utf-8")
            files = [empty]
            infos, refs, issues = val.classify_files(files)

            self.assertEqual(0, len(refs))
            self.assertEqual(1, len(issues))
            self.assertIn("YAML file is empty", issues[0].message)
            self.assertFalse(infos)  # empty file is skipped from infos

    def test_classify_files_with_invalid_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_dir = Path(tmp) / "config"
            config_dir.mkdir()
            bad = config_dir / "bad.yaml"
            bad.write_text("a: [", encoding="utf-8")
            infos, refs, issues = val.classify_files([bad])
            self.assertFalse(infos)
            self.assertFalse(refs)
            self.assertEqual(1, len(issues))
            self.assertIn("YAML syntax error", issues[0].message)

    def test_is_config_file_detection(self) -> None:
        launch_path = Path("foo.launch.yaml")
        config_path = Path("params.yaml")
        self.assertFalse(val.is_config_file(launch_path, {"launch": []}))
        self.assertTrue(val.is_config_file(config_path, {"some": "data"}))

    def test_collect_files_filters_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "launch").mkdir()
            (root / "other").mkdir()
            yaml_a = root / "config" / "a.yaml"
            yaml_b = root / "launch" / "b.yml"
            ignored = root / "other" / "c.yaml"
            yaml_a.write_text("{}", encoding="utf-8")
            yaml_b.write_text("{}", encoding="utf-8")
            ignored.write_text("{}", encoding="utf-8")

            collected = val.collect_files([str(root)])
            self.assertEqual({yaml_a, yaml_b}, set(collected))

            # Passing a single file path exercises the file branch.
            collected_single = val.collect_files([str(yaml_a)])
            self.assertEqual([yaml_a], collected_single)

    def test_collect_config_references_from_launch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            launch_file = Path(tmp) / "launch" / "main.launch.yaml"
            launch_file.parent.mkdir()
            launch_file.write_text("launch: []", encoding="utf-8")

            data = {
                "launch": [
                    {
                        "node": {
                            "pkg": "demo_pkg",
                            "exec": "demo",
                            "param": [{"from": "../config/params.yaml"}],
                        }
                    }
                ]
            }
            refs = val.collect_config_references_from_launch(launch_file, data)
            expected = (launch_file.parent / "../config/params.yaml").resolve()
            self.assertEqual({expected}, refs)

    def test_make_path_relative_to_file_absolute_passthrough(self) -> None:
        absolute = Path("/tmp/example.yaml")
        current = Path("/tmp/current/launch.yaml")
        self.assertEqual(
            absolute, val.make_path_relative_to_file(str(absolute), current)
        )

    def test_iter_launch_entries_handles_non_launch(self) -> None:
        data = {"launch": ["not-a-dict", {"node": {"pkg": "a", "exec": "b"}}]}
        entries = list(val.iter_launch_entries(data))
        self.assertEqual(1, len(entries))
        self.assertEqual({"pkg": "a", "exec": "b"}, entries[0][1])

    def test_iter_launch_entries_with_non_dict_input(self) -> None:
        self.assertEqual([], list(val.iter_launch_entries("not-dict")))
        self.assertEqual([], list(val.iter_launch_entries({"launch": {"not": "list"}})))

    def test_validate_with_schema_error_path_added(self) -> None:
        issues = val.validate_with_schema(
            data={"launch": "not-a-list"},
            schema=val.LAUNCH_SCHEMA,
            path=Path("bad.launch.yaml"),
            schema_name="launch-schema",
        )
        self.assertEqual(1, len(issues))
        self.assertIn("at ['launch']", issues[0].message)

    def test_named_namespace_root_key_is_accepted(self) -> None:
        # Regression: a named namespace key (e.g. '/athena') at the root may
        # group nested node configs, just like the '/**' wildcard. Previously
        # the schema required 'ros__parameters' directly under any named root
        # key and rejected this valid layout.
        data = {
            "/athena": {
                "global_costmap": {
                    "global_costmap": {
                        "ros__parameters": {"update_frequency": 1.0},
                    }
                },
                "local_costmap": {
                    "local_costmap": {
                        "ros__parameters": {"update_frequency": 5.0},
                    }
                },
            }
        }
        issues = val.validate_with_schema(
            data=data,
            schema=val.CONFIG_SCHEMA,
            path=Path("namespaced_costmap.yaml"),
            schema_name="config-schema",
        )
        self.assertEqual([], issues)

    def test_substitution_root_key_is_accepted(self) -> None:
        # A file loaded with allow_substs may key its configs by a launch argument
        data = {
            "$(var global_ns)": {
                "planner_server": {"ros__parameters": {"expected_frequency": 20.0}}
            }
        }
        issues = val.validate_with_schema(
            data=data,
            schema=val.CONFIG_SCHEMA,
            path=Path("planner.yaml"),
            schema_name="config-schema",
        )
        self.assertEqual([], issues)

    def test_named_node_root_key_is_accepted(self) -> None:
        # A plain node config at the root (with ros__parameters) still validates.
        data = {"planner_server": {"ros__parameters": {"expected_frequency": 20.0}}}
        issues = val.validate_with_schema(
            data=data,
            schema=val.CONFIG_SCHEMA,
            path=Path("planner.yaml"),
            schema_name="config-schema",
        )
        self.assertEqual([], issues)

    def test_string_node_block_is_rejected(self) -> None:
        # The namespace-container fallback must not swallow real shape errors:
        # a node config value must still be an object, never a bare string.
        data = {"planner_server": "should_be_an_object"}
        issues = val.validate_with_schema(
            data=data,
            schema=val.CONFIG_SCHEMA,
            path=Path("planner.yaml"),
            schema_name="config-schema",
        )
        self.assertEqual(1, len(issues))
        self.assertIn("config-schema validation error", issues[0].message)

    def test_check_files_no_input(self) -> None:
        exit_code = val.check_files([], verbose=True)
        self.assertEqual(0, exit_code)

    def test_check_files_success_and_failure(self) -> None:
        ok_files = val.collect_files(["test/examples/correct"])
        self.assertEqual(0, val.check_files(ok_files, isolated_ci=True, verbose=True))

        bad_files = val.collect_files(["test/examples/incorrect"])
        self.assertEqual(1, val.check_files(bad_files, isolated_ci=True, verbose=False))

    def test_hector_launch_manager_files_are_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            launch_dir = Path(tmp) / "launch"
            launch_dir.mkdir()
            hector_file = launch_dir / "hector_components.yaml"
            hector_file.write_text(
                textwrap.dedent(
                    """
                                    description: A very simple node
                                    launch:
                                        package: simple_node
                                        executable: simple_node
                                        arguments: simple_arg
                                    """
                ).strip(),
                encoding="utf-8",
            )

            result = val.validate_files(
                [hector_file], isolated_ci=False, auto_isolated_ci=False
            )

        self.assertEqual(0, result.error_count)
        self.assertEqual(0, result.num_launch)
        self.assertEqual(0, result.num_config)

    def test_parse_args_and_main_roundtrip(self) -> None:
        paths, isolated_ci, verbose, auto_isolated_ci = val.parse_args(
            ["foo", "--isolated-ci", "--verbose"]
        )
        self.assertEqual(["foo"], paths)
        self.assertTrue(isolated_ci)
        self.assertTrue(verbose)
        self.assertTrue(auto_isolated_ci)

        exit_code = val.main(["--isolated-ci", "test/examples/correct"])
        self.assertEqual(0, exit_code)

    def test_auto_isolated_ci_triggers_when_ament_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg_dir = self._make_fake_pkg(root, "demo_pkg")
            launch_dir = pkg_dir / "launch"
            cfg_dir = pkg_dir / "config"
            launch_dir.mkdir()
            cfg_dir.mkdir()
            launch_file = launch_dir / "auto.launch.yaml"
            launch_file.write_text(
                yaml.safe_dump(
                    {
                        "launch": [
                            {
                                "node": {
                                    "pkg": "demo_pkg",
                                    "exec": "demo",
                                    "param": [
                                        {
                                            "from": "$(find-pkg-share demo_pkg)/config/missing.yaml"
                                        }
                                    ],
                                }
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            with (
                mock.patch.object(val, "get_package_share_directory", None),
                mock.patch.object(val, "get_package_prefix", None),
            ):
                result = val.validate_files(
                    [launch_file], isolated_ci=False, auto_isolated_ci=True
                )

        self.assertTrue(result.isolated_ci)
        self.assertTrue(result.auto_isolated_triggered)
        self.assertEqual(0, result.error_count)

    def test_local_source_preferred_over_install_path(self) -> None:
        """When ament resolves to an install path but the package exists in the
        local workspace src/, the source path should be preferred."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg_dir = self._make_fake_pkg(root, "demo_pkg")
            launch_dir = pkg_dir / "launch"
            cfg_dir = pkg_dir / "config"
            launch_dir.mkdir()
            cfg_dir.mkdir()
            cfg_file = cfg_dir / "params.yaml"
            cfg_file.write_text("{}", encoding="utf-8")
            launch_path = launch_dir / "main.launch.yaml"

            # Simulate ament returning an install path where the file does NOT exist
            install_share = root / "install" / "demo_pkg" / "share" / "demo_pkg"
            install_share.mkdir(parents=True)

            data = {
                "launch": [
                    {
                        "node": {
                            "pkg": "demo_pkg",
                            "exec": "demo",
                            "param": [
                                {
                                    "from": "$(find-pkg-share demo_pkg)/config/params.yaml"
                                }
                            ],
                        }
                    }
                ]
            }

            with mock.patch.object(
                val,
                "get_package_share_directory",
                return_value=str(install_share),
            ):
                issues = val.check_launch_semantics(
                    launch_path, data, isolated_ci=False
                )
            # Should find the file in src/, not report it missing from install/
            self.assertFalse(issues)
