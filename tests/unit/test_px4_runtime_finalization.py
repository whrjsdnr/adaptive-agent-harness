"""Runtime preparation never inherits permission to compile or start simulators."""

import os

import pytest

from adaptive_agent_harness.porting.px4_runtime_finalization import (
    MESSAGES,
    finalized_runtime_environment,
    inspect_finalization_export,
    validate_generated_aliases,
    validate_ros_type_hashes,
    validate_runtime_data_commands,
    validate_runtime_data_graph,
)


def test_romfs_utilities_only():
    graph = {
        "romfs_gen_files_target": {"type": "UTILITY", "dependencies": ["copy_romfs"]},
        "copy_romfs": {"type": "UTILITY", "dependencies": []},
        "px4": {"type": "EXECUTABLE", "dependencies": []},
    }
    assert validate_runtime_data_graph(graph) == ("copy_romfs", "romfs_gen_files_target")
    graph["copy_romfs"]["dependencies"] = ["px4"]
    with pytest.raises(ValueError, match="COMPILED"):
        validate_runtime_data_graph(graph)


@pytest.mark.parametrize(
    "kind", ["EXECUTABLE", "STATIC_LIBRARY", "SHARED_LIBRARY", "OBJECT_LIBRARY"]
)
def test_compiled_romfs_dependency_blocks(kind):
    with pytest.raises(ValueError):
        validate_runtime_data_graph({"romfs_gen_files_target": {"type": kind, "dependencies": []}})


def test_romfs_cycle_and_missing():
    with pytest.raises(ValueError, match="CYCLE"):
        validate_runtime_data_graph(
            {
                "romfs_gen_files_target": {
                    "type": "UTILITY",
                    "dependencies": ["romfs_gen_files_target"],
                }
            }
        )
    with pytest.raises(ValueError):
        validate_runtime_data_graph({})


def test_official_data_generation_commands():
    validate_runtime_data_commands(
        "cd /opt/aah-build/px4_sitl_default/etc && /usr/bin/cmake -E tar xf /opt/aah-build/romfs.tar"
        " && /usr/bin/python3 /opt/aah-build/sources/PX4-Autopilot/Tools/serial/generate_config.py"
    )


@pytest.mark.parametrize(
    "command",
    [
        "",
        "/usr/bin/c++ test.cpp",
        "/usr/bin/ninja px4",
        "/bin/sh -c evil",
        "/usr/bin/cmake -E echo x;/usr/bin/g++ x.cpp",
        "/usr/bin/cmake -E echo x | /bin/sh",
        "/usr/bin/cmake -E echo $(evil)",
        "/usr/bin/python3 gen.py > /tmp/result",
        "/usr/bin/cmake --build /opt/aah-build --target px4",
        "/usr/bin/cmake -E env /usr/bin/c++ x.cpp",
        "/usr/bin/python3 -c 'print(1)'",
        "/usr/bin/python3 /tmp/replace.py",
    ],
)
def test_compiler_or_shell_commands_rejected(command):
    with pytest.raises(ValueError):
        validate_runtime_data_commands(command)


@pytest.fixture
def official_outputs():
    template = "#!/bin/sh\n${alias_string}\n"
    aliases = "alias param='px4-param --instance $px4_instance'\n"
    aliases += "alias gz_bridge='px4-gz_bridge --instance $px4_instance'\n"
    cpp = 'apps["param"] = param_main; apps["gz_bridge"] = gz_bridge_main;'
    cpp += 'apps["shutdown"] = shutdown_main;'
    return template.replace("${alias_string}", aliases), template, cpp


def test_official_generated_aliases_cover_all_modules(official_outputs):
    assert validate_generated_aliases(*official_outputs) == ("param", "gz_bridge")


def test_generated_module_may_share_a_fixed_template_command_name():
    template = '${builtin_apps_decl_string}\nvoid map(){\n${builtin_apps_string}\napps["shutdown"] = shutdown_main;\n}'
    cpp = template.replace("${builtin_apps_decl_string}", "extern int shutdown_main();").replace(
        "${builtin_apps_string}", 'apps["shutdown"] = shutdown_main;'
    )
    alias_template = "#!/bin/sh\n${alias_string}"
    alias = "#!/bin/sh\nalias shutdown='px4-shutdown --instance $px4_instance'\n"
    assert validate_generated_aliases(alias, alias_template, cpp, apps_template=template) == (
        "shutdown",
    )


@pytest.mark.parametrize(
    "mutation", ["missing", "extra", "duplicate", "tampered_template", "injection"]
)
def test_modified_or_incomplete_aliases_block(official_outputs, mutation):
    alias, template, cpp = official_outputs
    if mutation == "missing":
        cpp += 'apps["commander"] = commander_main;'
    elif mutation == "extra":
        cpp = 'apps["param"] = param_main;'
    elif mutation == "duplicate":
        alias += "alias param='px4-param --instance $px4_instance'\n"
    elif mutation == "tampered_template":
        alias = alias.replace("#!/bin/sh", "#!/bin/bash")
    else:
        alias += "rm -rf /\n"
    with pytest.raises(ValueError):
        validate_generated_aliases(alias, template, cpp)


def test_source_sha_does_not_count_as_ros_runtime_type_hash():
    with pytest.raises(ValueError):
        validate_ros_type_hashes({n: "a" * 64 for n in MESSAGES})
    validate_ros_type_hashes({n: "RIHS01_" + "a" * 64 for n in MESSAGES})
    with pytest.raises(ValueError):
        validate_ros_type_hashes({n: "RIHS01_" + "0" * 64 for n in MESSAGES})


def test_no_environment_or_library_path_inheritance(monkeypatch):
    monkeypatch.setenv("RMW_IMPLEMENTATION", "untrusted")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/untrusted:")
    env = finalized_runtime_environment()
    assert env["RMW_IMPLEMENTATION"] == "rmw_fastrtps_cpp"
    assert env["ROS_DOMAIN_ID"] == "42"
    assert "/tmp/untrusted" not in env["LD_LIBRARY_PATH"]
    assert "/opt/aah-build" not in env["LD_LIBRARY_PATH"]
    assert env["PX4_GZ_STANDALONE"] == "1"


def test_export_checks_module_links_and_content(tmp_path):
    folder = tmp_path / "runtime/bin"
    folder.mkdir(parents=True)
    (folder / "px4").write_bytes(b"verified executable fixture")
    (folder / "px4-param").symlink_to("px4")
    result = inspect_finalization_export(tmp_path, owner_uid=os.getuid())
    assert result["runtime/bin/px4-param"]["resolved"] == "runtime/bin/px4"
    assert result["runtime/bin/px4"]["bytes"] == 27


@pytest.mark.parametrize("target", ["/etc/passwd", "../../../etc/passwd", "px4-param", "missing"])
def test_export_unsafe_links_block(tmp_path, target):
    folder = tmp_path / "runtime/bin"
    folder.mkdir(parents=True)
    (folder / "px4-param").symlink_to(target)
    with pytest.raises(ValueError):
        inspect_finalization_export(tmp_path, owner_uid=os.getuid())


def test_export_hardlink_and_changed_owner_block(tmp_path):
    (tmp_path / "file").write_bytes(b"fixture")
    with pytest.raises(ValueError, match="OWNER"):
        inspect_finalization_export(tmp_path, owner_uid=os.getuid() + 1)
    os.link(tmp_path / "file", tmp_path / "alias")
    with pytest.raises(ValueError):
        inspect_finalization_export(tmp_path, owner_uid=os.getuid())
