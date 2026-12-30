"""Tests for the mock command dispatch."""

import pytest

from addon.server import rules
from addon.server.cam_tool import build_tool_json
from autodesk_fusion_mcp.mock import _DISPATCH, mock_command
from autodesk_fusion_mcp.tools import TOOLS
from tests.fakes.app import FakeApplication
from tests.fakes.appearance import (
    FakeAppearance,
    FakeMaterialLibraries,
    FakeMaterialLibrary,
)
from tests.fakes.bodies import (
    FakeBody,
    FakeBoundingBox,
    FakeFace,
    body_with_edges,
)
from tests.fakes.collection import FakeCollection
from tests.fakes.design import FakeComponent, FakeDesign, FakeOccurrence
from tests.fakes.features import FakeBRepCell, FakeMeasureManager, FakeThreadInfo
from tests.fakes.runtime import FakePoint3D
from tests.fakes.sketch import FakeSketch, xy_sketch_at

#: The three keys stripped from a successful mock reply to compare the tool's own.
_ENVELOPE_KEYS = frozenset({"ok", "deltas", "mode"})


class TestMockDispatchCoverage:
    """Every tool defined in tools.py must have a mock handler."""

    def test_every_tool_has_a_mock_handler(self):
        tool_names = {t["name"] for t in TOOLS}
        dispatch_names = set(_DISPATCH.keys())
        missing = tool_names - dispatch_names
        assert not missing, f"Tools without mock handlers: {missing}"


class TestMockResponseStructure:
    """Every mock response must be a dict and include 'mode': 'mock'."""

    @pytest.mark.parametrize("tool_name", [t["name"] for t in TOOLS])
    def test_response_is_dict_with_mode_mock(self, tool_name):
        result = mock_command(tool_name, {})
        assert isinstance(result, dict)
        assert result["mode"] == "mock"


class TestMockPing:
    def test_ping_returns_pong(self):
        result = mock_command("ping")
        assert result["status"] == "pong"
        assert result["mode"] == "mock"


class TestMockCheckpoint:
    def test_execute_code_reports_the_checkpoint_only_when_asked(self):
        asked = mock_command("execute_code", {"code": "1 + 1", "checkpoint": True})
        not_asked = mock_command("execute_code", {"code": "1 + 1"})

        assert asked["saved_before"] is False
        assert "no document to save" in asked["checkpoint_skipped"]
        assert "saved_before" not in not_asked

    def test_cam_create_operation_reports_the_checkpoint_only_when_asked(self):
        asked = mock_command(
            "cam_create_operation",
            {"setup_name": "Setup1", "strategy": "face", "checkpoint": True},
        )
        not_asked = mock_command(
            "cam_create_operation", {"setup_name": "Setup1", "strategy": "face"}
        )

        assert asked["saved_before"] is False
        assert "no document to save" in asked["checkpoint_skipped"]
        assert "saved_before" not in not_asked


class TestMockHealth:
    def test_health_answers_the_handler_s_keys(self):
        """The add-in answers `app_version`, `active_document`, `queue_depth`, `busy`
        and `main_thread_answered`; mock has no queue to measure, so it says null
        rather than inventing a zero."""
        result = mock_command("health")

        assert result["app_version"] == "2706.1.17"
        assert result["active_document"] == "MockDesign"
        assert result["queue_depth"] is None
        assert result["busy"] is False
        assert result["main_thread_answered"] is True
        assert result["mode"] == "mock"


class TestMockSceneQuery:
    def test_get_scene_info(self):
        result = mock_command("get_scene_info")
        assert "design_name" in result
        assert "bodies" in result
        assert "sketches" in result

    def test_get_object_info(self):
        result = mock_command("get_object_info", {"name": "TestBody"})
        assert result["name"] == "TestBody"
        assert "faces" in result

    def test_get_bounding_box(self):
        result = mock_command("get_bounding_box", {"name": "TestBody"})
        assert result["name"] == "TestBody"
        assert result["found"] is True
        assert result["min"] == [0.0, 0.0, 0.0]
        assert len(result["size"]) == 3
        assert len(result["center"]) == 3

    def test_import_mesh(self):
        result = mock_command(
            "import_mesh",
            {
                "file_path": "/tmp/wheel_arch.stl",
                "units": "mm",
            },
        )
        assert result["imported"] is True
        assert result["file_path"] == "/tmp/wheel_arch.stl"
        assert result["units"] == "mm"
        assert "mesh_name" in result
        assert "bounding_box" in result

    def test_import_mesh_refuses_a_step_path(self):
        result = mock_command("import_mesh", {"file_path": "part.step"})
        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert result["error_message"] == (
            "Not a mesh file: part.step — call import_step for a STEP file"
        )

    def test_import_step(self):
        result = mock_command(
            "import_step",
            {"file_path": "C:/parts/bolt.step", "component_name": "Holder"},
        )
        assert result["imported"] is True
        assert result["file_path"] == "C:/parts/bolt.step"
        assert result["target_component"] == "Holder"
        assert result["component"] == "Imported1"
        assert result["occurrence"] == "Imported1:1"
        assert result["bodies"] == ["Body1"]
        assert result["body_count"] == 1
        assert result["bounding_box"]["size"] == [1.0, 1.0, 1.0]
        assert result["deltas"]["body_count_delta"] == 1

    def test_import_step_refuses_a_path_that_is_not_a_step_file(self):
        result = mock_command("import_step", {"file_path": "part.obj"})
        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert result["error_message"] == "Not a STEP file: part.obj"
        assert result["hints"] == [
            "import_step takes a .step or .stp file.",
            "For a mesh (STL, OBJ, 3MF), call import_mesh.",
        ]

    def test_move_component(self):
        result = mock_command(
            "move_component",
            {
                "component_name": "A:1",
                "x": 2.0,
                "rotation_axis": "y",
                "rotation_angle": 90,
            },
        )
        assert result["feature_name"] == "Move1"
        assert result["component"] == "A:1"
        assert result["occurrence"] == "A:1"
        assert result["bodies"] == ["Body1"]
        assert result["body_count"] == 1
        assert result["translation"] == [2.0, 0, 0]
        assert result["rotation_axis"] == "y"
        assert result["rotation_angle"] == 90
        assert result["bounding_box"]["size"] == [1.0, 1.0, 1.0]
        assert result["deltas"]["body_count_delta"] == 1

    def test_move_component_refuses_an_unknown_axis(self):
        result = mock_command(
            "move_component",
            {"component_name": "A", "rotation_axis": "diagonal"},
        )
        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert result["error_message"] == (
            "Unknown rotation_axis 'diagonal' — use x, y or z"
        )

    def test_create_box_parametric_numeric(self):
        result = mock_command(
            "create_box_parametric",
            {
                "length": 56,
                "width": 30,
                "height": 25,
            },
        )
        assert result["created"] is True
        assert result["length"] == 56
        assert "body_name" in result
        assert "sketch_name" in result

    def test_create_box_parametric_expression(self):
        result = mock_command(
            "create_box_parametric",
            {
                "length": "boxL",
                "width": "boxW",
                "height": "boxH - wall_t",
                "body_name": "BoxRechts",
            },
        )
        assert result["body_name"] == "BoxRechts"
        assert result["height"] == "boxH - wall_t"

    def test_export_unified_infers_format(self):
        result = mock_command(
            "export",
            {
                "body_name": "BoxRechts",
                "file_path": "/tmp/BoxRechts.step",
            },
        )
        assert result["exported"] is True
        assert result["format"] == "step"
        assert result["body"] == "BoxRechts"

    def test_export_unified_explicit_format(self):
        result = mock_command(
            "export",
            {
                "format": "stl",
                "body_name": "Part1",
            },
        )
        assert result["format"] == "stl"


class TestMockSketch:
    def test_create_sketch(self):
        result = mock_command("create_sketch", {"plane": "yz"})
        assert "yz" in result["sketch_name"]
        assert result["plane"] == "yz"
        assert result["z_offset"] is None
        assert set(result) - _ENVELOPE_KEYS == {"sketch_name", "plane", "z_offset"}

    def test_draw_rectangle(self):
        result = mock_command("draw_rectangle", {"width": 5, "height": 3})
        assert result["width"] == 5
        assert result["height"] == 3
        assert set(result) - _ENVELOPE_KEYS == {
            "sketch",
            "width",
            "height",
            "model_origin",
        }

    def test_draw_circle(self):
        result = mock_command(
            "draw_circle",
            {
                "radius": 2.5,
                "center_x": 2,
                "center_y": 3,
                "center_z": 0.5,
            },
        )
        assert result["radius"] == 2.5
        assert result["center"] == [2, 3, 0.5]
        assert result["ignored_z"] == 0.5
        assert "sketch plane" in result["note"]
        assert set(result) - _ENVELOPE_KEYS == {
            "sketch",
            "radius",
            "center",
            "model_center",
            "ignored_z",
            "note",
        }

    def test_draw_line(self):
        result = mock_command(
            "draw_line",
            {
                "start_x": 0,
                "start_y": 0,
                "end_x": 10,
                "end_y": 5,
            },
        )
        assert result["start"] == [0, 0, 0]
        assert result["end"] == [10, 5, 0]
        assert set(result) - _ENVELOPE_KEYS == {
            "sketch",
            "start",
            "end",
            "model_start",
            "model_end",
        }


class TestMockFeatures:
    @pytest.mark.parametrize("command", ["extrude", "revolve", "sweep", "loft"])
    def test_an_unknown_operation_is_refused(self, command):
        """Mock mode answers the shared refusal for a mistyped operation."""
        result = mock_command(command, {"operation": "frobnicate"})

        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert result["error_message"] == (
            "Unknown operation 'frobnicate' — use new_body/join/cut/intersect"
        )
        assert result["hints"] == [
            "Fusion has no operation by that name; nothing was written.",
            "Features take new_body/join/cut/intersect, booleans join/cut/intersect.",
        ]

    def test_extrude(self):
        result = mock_command("extrude", {"height": 3, "operation": "cut"})
        assert result["height"] == 3
        assert result["operation"] == "cut"
        assert result["direction"] == "positive", "the handler's own default"
        assert result["feature_name"] == "Extrude1"

    def test_extrude_echoes_the_direction_it_judged(self):
        """An agent rehearsing needs to read back which side it asked for."""
        result = mock_command("extrude", {"height": 1.0, "direction": "negative"})

        assert result["ok"] is True
        assert result["direction"] == "negative"

    def test_an_unknown_extrude_direction_is_refused(self):
        """Mock mode must not rehearse the positive extrude the add-in refuses."""
        result = mock_command("extrude", {"height": 1.0, "direction": "both"})

        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert "symmetric" in result["error_message"]

    def test_revolve(self):
        result = mock_command("revolve", {"angle": 180})
        assert result["angle"] == 180
        assert result["axis_model_start"] == [0.0, 0.0, 0.0]
        assert result["axis_model_end"] == [10.0, 0.0, 0.0]

    def test_revolve_normalises_the_direction_to_ten_centimetres(self):
        result = mock_command(
            "revolve",
            {
                "angle": 180,
                "axis_origin_x": 1.0,
                "axis_origin_y": 2.0,
                "axis_origin_z": 3.0,
                "axis_direction_x": 0,
                "axis_direction_y": 5,
            },
        )
        assert result["axis_model_start"] == [1.0, 2.0, 3.0]
        assert result["axis_model_end"] == [1.0, 12.0, 3.0]

    def test_revolve_refuses_a_zero_length_axis_direction(self):
        result = mock_command(
            "revolve",
            {
                "angle": 90,
                "axis_direction_x": 0,
                "axis_direction_y": 0,
                "axis_direction_z": 0,
            },
        )
        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert "zero-length" in result["error_message"]

    def test_fillet(self):
        result = mock_command("fillet", {"radius": 0.5, "body_name": "Box"})
        assert result["feature_name"] == "Fillet1"
        assert result["radius"] == 0.5

    def test_chamfer(self):
        result = mock_command("chamfer", {"distance": 0.2, "body_name": "Box"})
        assert result["feature_name"] == "Chamfer1"
        assert result["distance"] == 0.2

    def test_shell(self):
        result = mock_command("shell", {"thickness": 0.3, "body_name": "Box"})
        assert result["feature_name"] == "Shell1"
        assert result["thickness"] == 0.3
        assert result["faces_removed"] == 1

    def test_mirror(self):
        result = mock_command("mirror", {"mirror_plane": "xz", "body_name": "Box"})
        assert result["feature_name"] == "Mirror1"
        assert result["mirror_plane"] == "xz"
        assert "new_body_name" not in result

    def test_create_hole_reports_the_keys_agents_verify_against(self):
        # actual_diameter / resolved_center let a caller check what was made
        # against what it asked for; mock mode must carry them.
        result = mock_command(
            "create_hole",
            {
                "diameter": 0.52,
                "depth": 0.6,
                "body_name": "Plate",
                "center_x": 22,
                "center_y": 1.5,
            },
        )
        assert result["actual_diameter"] == 0.52
        assert result["resolved_center"][:2] == [22, 1.5]
        # The add-in does not answer a body name: only feature_name, diameter,
        # depth, actual_diameter and resolved_center.
        assert "body_name" not in result
        # No cut_bodies: Feature.bodies reports the participant the handler set,
        # not what was cut, so the field would echo its own input. The measured
        # answer to "did it cut?" is the envelope's deltas.
        assert "cut_bodies" not in result

    def test_create_hole_answers_no_body_name(self):
        result = mock_command("create_hole", {"diameter": 0.5, "body_index": 1})
        assert result["ok"] is True
        assert "body_name" not in result
        assert "cut_bodies" not in result


class TestMockBodyOps:
    def test_move_body(self):
        result = mock_command("move_body", {"body_name": "B1", "x": 5, "z": 3})
        # The add-in's keys, so a rehearsal reads the same reply shape.
        assert result["body"] == "B1"
        assert result["feature_name"] == "Move1"
        assert result["translation"] == [5, 0, 3]

    def test_export_stl(self):
        result = mock_command("export_stl", {"body_name": "B1"})
        assert result["body_name"] == "B1"
        assert "file_path" in result

    def test_boolean_operation(self):
        result = mock_command(
            "boolean_operation",
            {
                "target_body": "A",
                "tool_body": "B",
                "operation": "cut",
            },
        )
        assert result["feature_name"] == "Combine1"
        assert result["target"] == "A"
        assert result["tool"] == "B"
        assert result["operation"] == "cut"


class TestMockSceneControl:
    def test_delete_all(self):
        result = mock_command("delete_all")
        assert result["deleted"] == {
            "timeline": 0,
            "joints": 0,
            "occurrences": 0,
            "construction": 0,
            "bodies": 1,
            "sketches": 1,
        }
        assert result["errors"] == []
        assert set(result) - _ENVELOPE_KEYS == {"deleted", "remaining", "errors"}

    def test_delete_all_sweeps_mocks_one_body(self):
        """Mock's scene is one body and one sketch; the synthetic "a body appeared"
        would invert the one command whose real effect is emptying the design."""
        result = mock_command("delete_all")

        assert result["deltas"]["body_count_delta"] == -1
        assert result["deltas"]["mass_g_delta"] == -7.85
        assert result["deltas"]["bbox_after"] is None
        assert result["remaining"] == {
            "bodies": 0,
            "sketches": 0,
            "occurrences": 0,
            "joints": 0,
            "construction": 0,
            "timeline": 0,
        }

    def test_undo(self):
        result = mock_command("undo")
        assert result["undone"] == "issued"
        assert result["verified"] is False
        assert "design_type" in result
        # an undo must not carry the synthetic "a body appeared" deltas
        assert "deltas" not in result


class TestMockExecuteCode:
    def test_execute_code(self):
        result = mock_command("execute_code", {"code": "1 + 1"})
        assert result["code"] == "1 + 1"
        assert "result" in result

    def test_execute_code_reports_that_mock_ran_nothing(self):
        """Mock executes no code, so it changed nothing - and the fabricated "a body
        appeared" deltas would claim a build mock never made. The add-in judges an
        unchanged snapshot with the same function, so both modes say the same thing
        about the same call.  The script must be one that may write: a provably
        read-only one carries neither key now (issue #209), and ``count = 1`` is one
        of those."""
        write_script = "design.rootComponent.bRepBodies.item(0).name = 'x'"
        result = mock_command("execute_code", {"code": write_script})

        assert result["deltas"]["body_count_delta"] == 0
        assert result["deltas"]["mass_g_delta"] == 0.0
        # Mock's scene already has its one body: the numbers say "unchanged from here",
        # not "nothing exists".
        assert result["deltas"]["body_count_before"] == 1
        assert result["warning"].startswith("nothing changed in the snapshot: ")

    def test_a_read_only_script_carries_neither_deltas_nor_the_warning(self):
        """The add-in's reply, rehearsed: absent keys, not fabricated ones.

        ``count = 1`` writes nothing, so the gate proves it read-only - and a mock that
        still attached the snapshot's deltas and the no-op warning would rehearse the
        noise #209 removed, in the mode a caller rehearses in.
        """
        result = mock_command("execute_code", {"code": "count = 1"})

        assert result["read_only"] is True
        assert "deltas" not in result
        assert "warning" not in result

    @pytest.mark.parametrize(
        "code",
        [
            "sorted([False], key=app.documents.add)",
            "get = app.activeDocument.deleteMe\nget()",
        ],
        ids=["callback", "alias"],
    )
    def test_a_script_the_gate_cannot_prove_read_only_keeps_deltas(self, code):
        """Mock answers from the same classifier, so a bypass rehearsal matches."""
        result = mock_command("execute_code", {"code": code})

        assert "read_only" not in result
        assert result["deltas"]["body_count_delta"] == 0
        assert result["warning"].startswith("nothing changed in the snapshot: ")

    def test_a_building_mutation_carries_no_warning(self):
        """The other half of the parity: mock's extrude really does add its body."""
        result = mock_command("extrude", {"height": 3.0})

        assert result["deltas"]["body_count_delta"] == 1
        assert "warning" not in result


class TestMockNewGeometry:
    def test_sweep(self):
        result = mock_command(
            "sweep",
            {
                "profile_index": 0,
                "path_sketch_name": "PathSketch1",
            },
        )
        assert result["feature_name"] == "Sweep1"
        assert "path_sketch_name" not in result

    def test_loft(self):
        result = mock_command(
            "loft",
            {
                "profile_sketch_names": ["Top", "Bottom"],
            },
        )
        assert result["feature_name"] == "Loft1"
        assert result["profile_count"] == 2

    def test_create_polygon(self):
        result = mock_command("create_polygon", {"sides": 8, "radius": 2})
        assert result["sides"] == 8
        assert result["radius"] == 2
        assert set(result) - _ENVELOPE_KEYS == {
            "sketch",
            "sides",
            "radius",
            "model_center",
        }

    def test_draw_arc(self):
        result = mock_command(
            "draw_arc",
            {
                "center_x": 0,
                "center_y": 0,
                "start_x": 1,
                "start_y": 0,
                "sweep_angle": 90,
            },
        )
        assert result["sweep_angle"] == 90
        assert set(result) - _ENVELOPE_KEYS == {
            "sketch",
            "sweep_angle",
            "model_center",
        }

    def test_create_hole(self):
        result = mock_command(
            "create_hole",
            {
                "diameter": 0.5,
                "depth": 2,
                "body_name": "Plate",
            },
        )
        assert result["diameter"] == 0.5
        assert result["depth"] == 2
        assert result["feature_name"] == "Hole1"

    def test_rectangular_pattern(self):
        result = mock_command(
            "rectangular_pattern",
            {
                "body_name": "Pin",
                "x_count": 3,
                "y_count": 2,
            },
        )
        assert result["x_count"] == 3
        assert result["y_count"] == 2
        # The handler's keys: `feature_name`, `x_count`, `y_count` - it never echoes the
        # body name or counts created bodies.
        assert result["feature_name"] == "RectangularPattern_mock"
        assert "created_bodies" not in result
        assert "body_name" not in result

    def test_circular_pattern(self):
        result = mock_command(
            "circular_pattern",
            {
                "body_name": "Lug",
                "count": 4,
                "axis": "z",
            },
        )
        assert result["count"] == 4
        # The handler's keys: it answers `feature_name`, `count` and `total_angle`, and
        # never echoes the body name or the axis it was given.
        assert result["feature_name"] == "CircularPattern_mock"
        assert "axis" not in result
        assert "body_name" not in result


class TestMockAssembly:
    def test_create_component(self):
        result = mock_command("create_component", {"name": "Bracket"})
        assert result["created"] is True
        assert result["name"] == "Bracket"
        assert set(result) - _ENVELOPE_KEYS == {"created", "name"}

    def test_add_joint(self):
        result = mock_command(
            "add_joint",
            {
                "component_one": "A",
                "component_two": "B",
                "joint_type": "revolute",
                "face_one": 0,
                "face_two": 0,
            },
        )
        assert result["created"] is True
        assert result["joint_type"] == "revolute"
        assert result["motion"] == "RevoluteJointMotion"
        assert set(result) - _ENVELOPE_KEYS == {
            "created",
            "joint_name",
            "joint_type",
            "motion",
            "snapped",
            "moved_components",
            "joint_origin",
            "primary_axis",
            "axis_world",
            "directions",
        }

    def test_list_components(self):
        """The add-in's row shape, including the qualifier its refusals point at."""
        result = mock_command("list_components")

        assert result["count"] == len(result["components"])
        assert [row["occurrence"] for row in result["components"]] == [
            None,
            "SubComponent1:1",
        ]
        assert [row["is_root"] for row in result["components"]] == [True, False]


class TestMockExport:
    def test_export_step(self):
        result = mock_command("export_step", {"body_name": "Shaft"})
        assert result["body_name"] == "Shaft"
        assert "file_path" in result

    def test_export_f3d(self):
        result = mock_command("export_f3d", {})
        assert result["exported"] is True
        assert result["file_path"] == "~/Desktop/MockDesign.f3d"
        assert set(result) - _ENVELOPE_KEYS == {"exported", "file_path"}

    def test_export_view_sheet_defaults(self):
        result = mock_command("export_view_sheet", {})
        assert result["html_path"].endswith("view_sheet.html")
        assert result["image_size"] == [1200, 900]
        view_names = [v["view"] for v in result["views"]]
        assert view_names == ["iso", "front", "top", "right"]
        for v in result["views"]:
            assert v["path"].endswith(f"{v['view']}.png")

    def test_export_view_sheet_custom(self):
        result = mock_command(
            "export_view_sheet",
            {
                "title": "Orb v0.4",
                "views": ["iso", "front", "right"],
                "image_size": [1920, 1080],
                "output_dir": "/tmp/orb_views",
            },
        )
        assert result["title"] == "Orb v0.4"
        assert result["image_size"] == [1920, 1080]
        assert result["output_dir"] == "/tmp/orb_views"
        assert [v["view"] for v in result["views"]] == ["iso", "front", "right"]


class TestMockParameters:
    def test_get_parameters(self):
        result = mock_command("get_parameters")
        assert result["count"] == len(result["parameters"])
        assert len(result["parameters"]) > 0
        assert result["parameters"][0] == {
            "name": "width",
            "value": 1.0,
            "expression": "10.0 mm",
            "unit": "mm",
            "comment": "",
        }
        assert set(result["parameters"][0]) == {
            "name",
            "value",
            "expression",
            "unit",
            "comment",
        }
        assert set(result) - _ENVELOPE_KEYS == {"parameters", "count"}

    def test_create_parameter(self):
        result = mock_command(
            "create_parameter",
            {
                "name": "wall_thickness",
                "value": 2.0,
                "unit": "mm",
            },
        )
        assert result["created"] is True
        assert result["name"] == "wall_thickness"
        assert result["value"] == 2.0
        assert result["unit"] == "mm"
        assert set(result) - _ENVELOPE_KEYS == {
            "created",
            "name",
            "value",
            "unit",
            "expression",
        }

    def test_set_parameter(self):
        result = mock_command(
            "set_parameter",
            {
                "name": "wall_thickness",
                "value": 3.0,
            },
        )
        assert result["name"] == "wall_thickness"
        assert result["value"] == 3.0

    def test_delete_parameter(self):
        result = mock_command("delete_parameter", {"name": "wall_thickness"})
        assert result["name"] == "wall_thickness"
        assert result["deleted"] is True


class TestMockParametersRefuseNonFiniteValues:
    """The add-in refuses Infinity/NaN; mock mode must not advertise them.

    ``json.loads`` accepts those literals, so a caller can deliver one. Mock
    mode advertises itself as agreeing with the add-in, and an ``ok: True``
    carrying ``"inf mm"`` would hide the very failure the add-in refuses.
    """

    @pytest.mark.parametrize(
        ("value", "rendered"),
        [(float("inf"), "inf"), (float("-inf"), "-inf"), (float("nan"), "nan")],
    )
    def test_create_parameter_refuses_a_non_finite_value(self, value, rendered):
        result = mock_command(
            "create_parameter",
            {"name": "wall_thickness", "value": value, "unit": "mm"},
        )
        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert result["error_message"].startswith("invalid parameter value")
        assert rendered in result["error_message"]
        assert result["hints"], "the hints come from classify(), not from prose"
        # The finiteness rule, not the generic INVALID_INPUT one that blames units.
        assert not any("unit" in hint.lower() for hint in result["hints"])
        assert result["mode"] == "mock"
        assert "expression" not in result

    @pytest.mark.parametrize(
        ("value", "rendered"),
        [(float("inf"), "inf"), (float("-inf"), "-inf"), (float("nan"), "nan")],
    )
    def test_set_parameter_refuses_a_non_finite_value(self, value, rendered):
        result = mock_command(
            "set_parameter", {"name": "wall_thickness", "value": value}
        )
        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert rendered in result["error_message"]
        # set_parameter is a mutation mock, but a refusal must not report the
        # synthetic "body appeared" deltas.
        assert "deltas" not in result

    def test_a_finite_value_still_creates_the_parameter(self):
        result = mock_command(
            "create_parameter",
            {"name": "wall_thickness", "value": 2.5, "unit": "mm"},
        )
        assert result["ok"] is True
        assert result["expression"] == "2.5 mm"

    def test_a_finite_value_still_sets_the_parameter(self):
        result = mock_command("set_parameter", {"name": "wall_thickness", "value": 3.0})
        assert result["ok"] is True
        assert "deltas" in result


class TestMockConstraints:
    def test_add_constraint_coincident(self):
        result = mock_command(
            "add_constraint",
            {
                "constraint_type": "coincident",
                "entity_one": 0,
                "entity_two": 3,
            },
        )
        assert result["sketch"] == "Sketch1"
        assert result["constraint_type"] == "coincident"
        assert set(result) - _ENVELOPE_KEYS == {"sketch", "constraint_type"}

    def test_add_dimension_distance(self):
        result = mock_command(
            "add_dimension",
            {
                "dimension_type": "distance",
                "value": 5.0,
                "entity_one": 0,
                "entity_two": 1,
            },
        )
        assert result["sketch"] == "Sketch1"
        assert result["dimension_type"] == "distance"
        assert result["value"] == 5.0
        assert set(result) - _ENVELOPE_KEYS == {
            "sketch",
            "dimension_type",
            "value",
        }


class TestMockConstructionGeometry:
    def test_create_construction_plane_tangent_answers_the_handlers_keys(self):
        """The rehearsal path for the form this PR added: no design, no body lookup."""
        reply = mock_command(
            "create_construction_plane",
            {
                "method": "tangent",
                "body_name": "Body1",
                "face_index": 0,
                "plane": "xz",
            },
        )

        assert reply["created"] is True
        assert reply["method"] == "tangent"
        # The handler's keys plus the envelope's own: `plane_name` was never one.
        assert {"created", "name", "method"} <= set(reply)

    def test_mock_refuses_an_unset_plane_for_every_method_that_resolves_one(self):
        """The add-in refuses `None` and `''` alike, for `offset`, `angle` and
        `midplane`. Mock skipping an absent name rehearsed success for a call the
        add-in answers `Unknown plane None` - an MCP caller's `plane` is optional."""
        for params in (
            {"method": "offset", "offset": 5},
            {"method": "angle", "angle": 30},
            {"method": "midplane", "plane_one": "xy"},
        ):
            reply = mock_command("create_construction_plane", params)

            assert reply.get("created") is not True, params
            assert reply["error_kind"] == "INVALID_INPUT", params
            assert "Unknown plane" in reply["error_message"], params

    def test_mock_ignores_a_plane_name_the_chosen_branch_never_reads(self):
        """`offset` never resolves `plane_one`, and a tangent call with a point never
        resolves `plane`: inventing a refusal for either would answer a call the add-in
        builds."""
        offset = mock_command(
            "create_construction_plane",
            {"method": "offset", "plane": "xy", "offset": 5, "plane_one": "zz"},
        )
        tangent = mock_command(
            "create_construction_plane",
            {
                "method": "tangent",
                "body_name": "Body1",
                "face_index": 0,
                "point_one": [0.0, 0.0, 5.0],
                "plane": "",
            },
        )

        assert offset["created"] is True
        assert tangent["created"] is True

    def test_mock_refuses_a_plane_name_the_add_in_refuses(self):
        """`plane="zz"` is truthy, so the shape rule passes it: without the name check
        mock built a plane the handler refuses before Fusion is asked."""
        reply = mock_command(
            "create_construction_plane",
            {
                "method": "tangent",
                "body_name": "Body1",
                "face_index": 0,
                "plane": "zz",
            },
        )

        assert reply["error_kind"] == "INVALID_INPUT"
        assert "Unknown plane 'zz'" in reply["error_message"]

    def test_create_construction_plane_offset(self):
        result = mock_command(
            "create_construction_plane",
            {
                "method": "offset",
                "plane": "xy",
                "offset": 5,
            },
        )
        assert result["method"] == "offset"
        # The handler's keys: `created`, the plane `name`, and the method.
        assert result["created"] is True
        assert "name" in result

    def test_create_construction_axis_two_points(self):
        result = mock_command(
            "create_construction_axis",
            {
                "method": "two_points",
                "point_one": [0, 0, 0],
                "point_two": [1, 0, 0],
            },
        )
        assert result["method"] == "two_points"
        # The handler's keys: `created`, the axis `name`, and the method.
        assert result["created"] is True
        assert "name" in result


class TestMockSplines:
    def test_draw_spline_fit_points(self):
        pts = [[0, 0], [1, 2], [3, 1], [5, 0]]
        result = mock_command(
            "draw_spline",
            {
                "spline_type": "fit_points",
                "points": pts,
            },
        )
        assert result["spline_type"] == "fit_points"
        assert result["points_count"] == 4
        assert set(result) - _ENVELOPE_KEYS == {
            "sketch",
            "spline_type",
            "points_count",
            "model_points",
        }

    def test_draw_spline_control_points(self):
        pts = [[0, 0, 0], [1, 2, 0], [3, 1, 0]]
        result = mock_command(
            "draw_spline",
            {
                "spline_type": "control_points",
                "points": pts,
                "degree": 3,
            },
        )
        assert result["spline_type"] == "control_points"


class TestMockCurveOps:
    def test_offset_curve(self):
        result = mock_command(
            "offset_curve",
            {
                "curve_index": 0,
                "offset_distance": 0.5,
            },
        )
        assert result["sketch"] == "Sketch1"
        assert result["offset_distance"] == 0.5
        assert set(result) - _ENVELOPE_KEYS == {"sketch", "offset_distance"}

    def test_trim_curve(self):
        result = mock_command(
            "trim_curve",
            {
                "curve_index": 2,
                "point_x": 1.0,
                "point_y": 0.5,
            },
        )
        assert result["sketch"] == "Sketch1"
        assert result["trimmed"] is True
        assert set(result) - _ENVELOPE_KEYS == {"sketch", "trimmed"}

    def test_extend_curve(self):
        result = mock_command(
            "extend_curve",
            {
                "curve_index": 1,
                "point_x": 5.0,
                "point_y": 0,
            },
        )
        assert result["sketch"] == "Sketch1"
        assert result["extended"] is True
        assert set(result) - _ENVELOPE_KEYS == {"sketch", "extended"}


class TestMockAdvancedFeatures:
    def test_create_thread(self):
        result = mock_command(
            "create_thread",
            {
                "body_name": "Bolt",
                "face_index": 0,
                "thread_designation": "M8x1.25",
                "is_modeled": True,
            },
        )
        assert result["feature_name"] == "Thread1"
        assert result["thread_designation"] == "M8x1.25"
        assert result["thread_type"] == "ISO Metric profile"
        # External by default, so the ISO external class - the same conditional
        # default the handler applies.
        assert result["thread_class"] == "6g"
        assert result["is_internal"] is False
        # The add-in's keys, and null where mock has no face to measure.
        assert result["face_diameter_cm"] is None
        assert result["thread_diameter_cm"] is None
        assert "body_name" not in result
        assert "is_modeled" not in result
        assert "note" not in result

    def test_draft_faces(self):
        result = mock_command(
            "draft_faces",
            {
                "body_name": "Housing",
                "angle": 3,
            },
        )
        # The add-in's keys (handler_features.py::draft_faces, :1231): the feature
        # it created, not the body it was handed.  The value is mock's own - it
        # resolves no features.
        assert result["feature_name"] == "Draft1"
        assert result["angle"] == 3
        assert result["face_count"] == 4
        assert set(result) - _ENVELOPE_KEYS == {
            "feature_name",
            "angle",
            "face_count",
        }

    def test_draft_faces_counts_the_named_faces(self):
        result = mock_command(
            "draft_faces",
            {"body_name": "Housing", "angle": 3, "face_indices": [1, 3, 1]},
        )
        # The handler's _faces_by_index dedupes (handler_features.py:388-389).
        assert result["face_count"] == 2

    def test_split_body(self):
        result = mock_command("split_body", {"body_name": "Block"})
        # The add-in's keys (handler_features.py::split_body, :1254): the plane
        # branch answers feature_name and the plane; the old mock answered body_name
        # and result_bodies, a key the add-in never sends.
        assert result["feature_name"] == "Split1"
        assert result["splitting_plane"] == "xy"
        assert set(result) - _ENVELOPE_KEYS == {
            "feature_name",
            "splitting_plane",
        }

    def test_split_body_echoes_the_plane_it_was_given(self):
        result = mock_command(
            "split_body", {"body_name": "Block", "splitting_plane": "xz"}
        )
        assert result["splitting_plane"] == "xz"

    def test_split_body_by_body(self):
        result = mock_command(
            "split_body", {"body_name": "Block", "splitting_body": "Tool"}
        )
        # The other branch (:1253) answers splitting_body instead of the plane.
        assert result["feature_name"] == "Split1"
        assert result["splitting_body"] == "Tool"
        assert set(result) - _ENVELOPE_KEYS == {
            "feature_name",
            "splitting_body",
        }

    def test_split_body_an_empty_splitting_body_uses_the_plane(self):
        result = mock_command(
            "split_body", {"body_name": "Block", "splitting_body": ""}
        )
        assert result["feature_name"] == "Split1"
        assert result["splitting_plane"] == "xy"
        assert set(result) - _ENVELOPE_KEYS == {
            "feature_name",
            "splitting_plane",
        }

    def test_split_face(self):
        result = mock_command("split_face", {"body_name": "Block"})
        # The add-in answers feature_name only (handler_features.py::split_face,
        # :1275) — the old mock answered body_name and a faces_split count the
        # add-in never sends.
        assert result["feature_name"] == "SplitFace1"
        assert set(result) - _ENVELOPE_KEYS == {"feature_name"}

    def test_offset_faces(self):
        result = mock_command(
            "offset_faces",
            {
                "body_name": "Box",
                "distance": 0.2,
            },
        )
        # The add-in's keys, not mock's: it answers the feature it created
        # (handler_features.py::offset_faces), so a rehearsal reads the name under the
        # key the add-in uses.  The value is mock's own - it resolves no features.
        assert result["feature_name"] == "Offset1"
        assert result["distance"] == 0.2
        assert set(result) - _ENVELOPE_KEYS == {"feature_name", "distance"}

    def test_scale_body(self):
        result = mock_command(
            "scale_body",
            {
                "body_name": "Widget",
                "scale": 2.0,
                "anchor_x": 1.0,
            },
        )
        assert result["feature_name"] == "Scale1"
        assert result["scale"] == 2.0
        assert result["anchor"] == [1.0, 0, 0]
        assert result["reference_sketch"] == "ReferenceSketch_mock"

    def test_scale_body_non_uniform_reports_three_factors(self):
        result = mock_command(
            "scale_body",
            {
                "body_name": "Widget",
                "scale": 1.0,
                "scale_x": 2.0,
                "scale_y": 3.0,
                "scale_z": 4.0,
            },
        )
        assert result["scale_x"] == 2.0
        assert result["scale_y"] == 3.0
        assert result["scale_z"] == 4.0
        assert "scale" not in result


class TestMockDirectPrimitives:
    def test_create_box(self):
        result = mock_command(
            "create_box",
            {
                "length": 10,
                "width": 5,
                "height": 3,
            },
        )
        assert result["created"] is True
        assert result["length"] == 10
        assert result["width"] == 5
        assert result["height"] == 3
        assert "body_name" not in result

    def test_create_cylinder(self):
        result = mock_command(
            "create_cylinder",
            {
                "radius": 2,
                "height": 8,
            },
        )
        assert result["created"] is True
        assert result["radius"] == 2
        assert result["height"] == 8

    def test_create_sphere(self):
        result = mock_command("create_sphere", {"radius": 3})
        assert result["created"] is True
        assert result["radius"] == 3

    def test_create_torus(self):
        result = mock_command(
            "create_torus",
            {
                "major_radius": 5,
                "minor_radius": 1,
            },
        )
        assert result["created"] is True
        assert result["major_radius"] == 5
        assert result["minor_radius"] == 1


class TestMockAssemblyExtended:
    def test_create_as_built_joint(self):
        result = mock_command(
            "create_as_built_joint",
            {
                "component_one": "Arm",
                "component_two": "Base",
                "joint_type": "revolute",
                "face_one": 0,
                "face_two": 0,
            },
        )
        assert result["created"] is True
        assert result["joint_type"] == "revolute"
        assert result["kept_current_positions"] is True
        assert set(result) - _ENVELOPE_KEYS == {
            "created",
            "joint_name",
            "joint_type",
            "motion",
            "kept_current_positions",
        }

    def test_create_rigid_group(self):
        result = mock_command(
            "create_rigid_group",
            {
                "component_names": ["A", "B", "C"],
            },
        )
        assert result["created"] is True
        assert result["component_count"] == 3
        assert set(result) - _ENVELOPE_KEYS == {"created", "component_count"}


class TestMockInspection:
    def test_measure_distance(self):
        result = mock_command(
            "measure_distance",
            {
                "entity_one": "Body1",
                "entity_two": "Body2",
            },
        )
        assert isinstance(result["distance"], float)
        assert result["point_one"] == [0, 0, 0]
        assert set(result) - _ENVELOPE_KEYS == {
            "distance",
            "point_one",
            "point_two",
        }

    def test_measure_angle(self):
        result = mock_command(
            "measure_angle",
            {
                "entity_one": "TopFace",
                "entity_two": "SideFace",
            },
        )
        assert result["angle_degrees"] == 90.0
        assert set(result) - _ENVELOPE_KEYS == {"angle_degrees"}

    def test_get_physical_properties(self):
        result = mock_command(
            "get_physical_properties",
            {
                "body_name": "Bracket",
            },
        )
        # Both sides name the body they answered about: a component name resolves to
        # its single body, so the numbers are otherwise about a body nobody named.
        assert result["body_name"] == "Bracket"
        assert result["component"] is None
        assert result["occurrence"] is None
        assert "mass" in result
        assert "volume" in result
        assert "area" in result
        assert "center_of_mass" in result
        # One scene, one body: the reply has to be the mass mock's synthetic deltas
        # move, and the density has to be that mass over that volume.  Key presence
        # alone let `mass: 0.785` sit beside `density: 0.00785` until #222.
        assert result["mass"] == pytest.approx(0.00785)
        assert result["mass"] == pytest.approx(result["density"] * result["volume"])

    def test_create_section_analysis(self):
        result = mock_command(
            "create_section_analysis",
            {
                "plane": "xz",
                "offset": 2.5,
            },
        )
        assert result["created"] is True
        assert result["plane"] == "xz"
        assert result["offset"] == 2.5
        assert "analysis_name" in result
        assert set(result) - _ENVELOPE_KEYS == {
            "created",
            "analysis_name",
            "plane",
            "offset",
        }

    def test_check_interference(self):
        result = mock_command(
            "check_interference",
            {
                "component_names": ["Gear1", "Gear2"],
            },
        )
        assert result["interferences"] == []
        assert result["count"] == 0
        assert set(result) - _ENVELOPE_KEYS == {"interferences", "count"}


class TestMockAppearance:
    def test_set_appearance(self):
        result = mock_command(
            "set_appearance",
            {
                "target_name": "Housing",
                "appearance_name": "Aluminum - Anodized Red",
            },
        )
        assert result["target"] == "Housing"
        assert result["appearance"] == "Aluminum - Anodized Red"
        assert result["applied"] is True
        assert set(result) - _ENVELOPE_KEYS == {"applied", "target", "appearance"}


class TestMockProjectGeometry:
    def test_project_geometry(self):
        result = mock_command(
            "project_geometry",
            {
                "source_name": "TopEdge",
                "sketch_name": "Sketch2",
            },
        )
        # The keys the real handler reports, not the request's own names: mock
        # mode exists so an agent can rehearse against the real envelope.
        assert result["source"] == "TopEdge"
        assert result["sketch"] == "Sketch2"
        assert result["is_linked"] is True
        assert "projected_curves" in result


class TestMockTimelineControl:
    """The timeline mocks carry real mode's fields for the paths they model.

    Two paths are deliberately not modelled — a cascade's counts and a marker the mock
    keeps no state for — and each says so in its own test and docstring rather than
    inventing numbers a rehearsal would then trust.
    """

    def test_set_timeline_position_has_real_modes_keys_plus_its_mock_only_note(self):
        """Real mode's keys but for ``deltas``, plus mock-only ``note`` and ``mode``."""
        result = mock_command("set_timeline_position", {"position": 2})

        assert set(result) == {
            "moved",
            "previous_marker_position",
            "marker_position",
            "direction",
            "timeline_count",
            "index",
            "feature_at_cursor",
            "bodies_visible",
            "note",
            "ok",
            "mode",
        }
        assert result["index"] == 1
        assert result["direction"] == "back"
        # The mock keeps no marker, so the field is a fiction it has to flag.
        assert "keeps no marker state" in result["note"]

    def test_set_timeline_position_hides_every_body_at_position_zero(self):
        """A rollback to 0 has nothing applied, so nothing is visible."""
        result = mock_command("set_timeline_position", {"position": 0})

        assert result["marker_position"] == 0
        assert result["bodies_visible"] == 0

    def test_delete_feature_has_the_keys_real_mode_returns(self):
        result = mock_command("delete_feature", {"feature_name": "Feature4"})

        assert set(result) == {
            "deleted",
            "feature",
            "index",
            "timeline_count_before",
            "timeline_count_after",
            "previous_marker_position",
            "marker_position",
            "bodies_visible",
            "also_deleted",
            "ok",
            "mode",
        }
        assert result["index"] == 3
        assert (result["previous_marker_position"], result["marker_position"]) == (4, 3)

    def test_a_cascade_delete_omits_the_marker_and_flags_its_counts(self):
        """A cascade's marker is omitted and its counts say what they really are."""
        result = mock_command(
            "delete_feature", {"feature_name": "Feature1", "allow_cascade": True}
        )

        assert result["deleted"] is True
        assert "marker_position" not in result
        assert "bodies_visible" not in result
        assert "does not simulate a cascade" in result["note"]

    def test_delete_feature_last_entry(self):
        result = mock_command("delete_feature", {"feature_name": "Feature4"})

        assert result["deleted"] is True
        assert result["feature"] == "Feature4"
        assert (result["timeline_count_before"], result["timeline_count_after"]) == (
            4,
            3,
        )
        assert result["also_deleted"] == []

    def test_delete_feature_refuses_a_mid_history_entry(self):
        result = mock_command("delete_feature", {"feature_name": "Feature1"})

        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert "followed by 3" in result["error_message"]

    def test_delete_feature_accepts_a_cascade_when_asked(self):
        result = mock_command(
            "delete_feature", {"feature_name": "Feature1", "allow_cascade": True}
        )

        assert result["deleted"] is True
        assert result["feature"] == "Feature1"

    def test_set_timeline_position(self):
        result = mock_command("set_timeline_position", {"position": 2})

        assert result["marker_position"] == 2
        assert result["previous_marker_position"] == 4
        assert result["direction"] == "back"
        # A rollback removes bodies: the synthetic "body appeared" deltas would
        # describe the opposite of what happened.
        assert "deltas" not in result

    def test_set_timeline_position_refuses_two_selectors(self):
        result = mock_command(
            "set_timeline_position", {"position": 1, "feature_name": "Feature1"}
        )

        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"

    def test_get_timeline(self):
        result = mock_command("get_timeline")

        # The marker it reports is a fixture, not state: say so, or a rehearsal of
        # set_timeline_position then get_timeline reads a fiction nobody flagged.
        assert "keeps no marker state" in result["note"]

        assert result["timeline_count"] == 4
        assert result["marker_position"] == 4
        assert result["marker_feature"] == "Feature4"
        assert result["truncated"] is False
        assert [item["name"] for item in result["items"]] == [
            "Feature1",
            "Feature2",
            "Feature3",
            "Feature4",
        ]
        assert result["mode"] == "mock"

    def test_get_timeline_clips_to_the_limit(self):
        result = mock_command("get_timeline", {"limit": 2})

        assert len(result["items"]) == 2
        assert result["timeline_count"] == 4
        assert result["truncated"] is True

    def test_suppress_feature(self):
        result = mock_command("suppress_feature", {"feature_name": "Extrude1"})
        assert result["feature"] == "Extrude1"
        assert result["suppressed"] is True
        assert "feature_name" not in result

    def test_unsuppress_feature(self):
        result = mock_command("unsuppress_feature", {"feature_name": "Extrude1"})
        assert result["feature"] == "Extrude1"
        assert result["unsuppressed"] is True
        assert "suppressed" not in result


class TestMockSurfaceOps:
    def test_patch_surface(self):
        result = mock_command("patch_surface", {"sketch_name": "Boundary1"})
        assert result["feature_name"] == "SurfacePatch1"
        assert result["continuity"] == "connected"

    def test_stitch_surfaces(self):
        result = mock_command(
            "stitch_surfaces",
            {
                "body_names": ["Surf1", "Surf2"],
            },
        )
        assert result["feature_name"] == "SurfaceStitch1"
        assert result["body_count"] == 2

    def test_thicken_surface(self):
        result = mock_command(
            "thicken_surface",
            {
                "body_name": "Surf1",
                "thickness": 0.2,
            },
        )
        assert result["feature_name"] == "Thicken1"
        assert result["thickness"] == 0.2
        assert result["direction"] == "symmetric"
        assert "result_body" not in result

    def test_an_unknown_thicken_direction_is_refused(self):
        """Mock mode must not answer one-sided for a direction it cannot read.

        The handler reads ``symmetric`` by equality, so an unread value builds on one
        side; a mock that echoed it with ``ok: true`` would let an agent rehearse the
        call the add-in refuses.
        """
        result = mock_command(
            "thicken_surface",
            {"body_name": "Surf1", "thickness": 0.2, "direction": "both"},
        )

        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert "symmetric" in result["error_message"]

    def test_ruled_surface(self):
        result = mock_command(
            "ruled_surface",
            {
                "body_name": "Body1",
                "edge_index": 2,
                "distance": 1.5,
            },
        )
        assert result["distance"] == 1.5
        assert result["rule_type"] == "normal"
        assert result["feature_name"] == "SurfaceRuled1"
        assert "edge_index" not in result
        assert "result_body" not in result

    def test_an_internal_thread_defaults_to_the_internal_class(self):
        result = mock_command(
            "create_thread", {"body_name": "Nut", "is_internal": True}
        )

        assert result["is_internal"] is True
        assert result["thread_class"] == "6H"

    def test_an_unknown_rule_type_is_refused(self):
        """Mock mode must not echo a call Fusion rejects with ok: true.

        The body is named because ``ruled_surface`` looks it up before it judges the
        rule type — the handler would refuse an empty name first, too.
        """
        result = mock_command(
            "ruled_surface", {"body_name": "Body1", "rule_type": "Tangent"}
        )

        assert result["ok"] is False
        assert "normal" in result["error_message"]

    def test_trim_surface(self):
        result = mock_command(
            "trim_surface",
            {
                "body_name": "Surf1",
                "keep_cells": [0],
                "tool_name": "Cutter",
            },
        )
        assert result["feature_name"] == "SurfaceTrim1"
        assert result["body_name"] == "Surf1"
        assert result["kept_cells"] == [0]
        # The mock has no geometry to split, so this is a shape, not a measurement:
        # one cell survives per index plus the one a trim has to remove.
        assert result["cells"] == 2
        assert "tool_name" not in result
        assert "tool_plane" not in result
        assert "trimmed" not in result

    def test_trim_surface_replies_indices_as_the_add_in_does(self):
        """A numeric string is admitted by the rule; the reply carries the int.

        The set and the sort are the add-in's too: it answers ``sorted(kept)`` over a
        set, so a repeated or reversed list answers once and in order on both sides.
        """
        result = mock_command(
            "trim_surface",
            {
                "body_name": "Surf1",
                "keep_cells": ["0", "1"],
                "tool_name": "Cutter",
            },
        )

        assert result["kept_cells"] == [0, 1]

    def test_trim_surface_replies_kept_cells_sorted_and_once(self):
        """The add-in answers ``sorted(kept)`` over a set; mock must not differ."""
        result = mock_command(
            "trim_surface",
            {
                "body_name": "Surf1",
                "keep_cells": [1, 0, 1],
                "tool_name": "Cutter",
            },
        )

        assert result["kept_cells"] == [0, 1]
        assert result["cells"] == 3


class TestMockSheetMetal:
    def test_create_base_flange(self):
        result = mock_command("create_base_flange", {"sketch_name": "Sketch1"})
        assert result["feature_name"] == "BaseFlange1"
        assert result["body"] == "Body1"
        assert result["is_sheet_metal"] is True
        assert result["sheet_metal_rule"] == "Steel"
        assert result["sketch"] == "Sketch1"

    def test_create_base_flange_defaults_the_sketch_name(self):
        result = mock_command("create_base_flange", {"profile_index": 1})
        assert result["sketch"] == "Sketch_mock_xy"

    def test_create_flange(self):
        result = mock_command(
            "create_flange",
            {
                "body_name": "Sheet1",
                "edge_index": 0,
                "distance": 2.0,
            },
        )
        assert result["feature_name"] == "Flange1"
        assert result["distance"] == 2.0
        assert result["angle"] == 90

    def test_create_bend(self):
        result = mock_command(
            "create_bend",
            {
                "body_name": "Sheet1",
                "stationary_face_index": 1,
                "bend_line_sketch": "Sketch1",
                "angle": 45,
            },
        )
        assert result["feature_name"] == "Bend1"
        assert result["angle"] == 45
        assert result["line_position"] == "center"

    def test_flat_pattern(self):
        result = mock_command("flat_pattern", {"body_name": "Sheet1"})
        assert result["feature_name"] == "FlatPattern1"

    def test_unfold(self):
        result = mock_command(
            "unfold",
            {
                "body_name": "Sheet1",
                "bend_indices": [0, 2, 3],
            },
        )
        assert result["feature_name"] == "Unfold1"


class TestMockCAM:
    def test_cam_create_setup(self):
        result = mock_command(
            "cam_create_setup",
            {
                "body_name": "Part1",
                "name": "MySetup",
            },
        )
        # The handler's keys: `name`, `body`, and the stock under `stock_applied`.
        assert result["name"] == "MySetup"
        assert result["body"] == "Part1"
        assert result["operation_type"] == "milling"
        assert result["stock_applied"] == {"stock_mode": "default"}

    def test_cam_create_operation(self):
        result = mock_command(
            "cam_create_operation",
            {
                "setup_name": "Setup1",
                "strategy": "adaptive2d",
                "name": "Rough1",
            },
        )
        assert result["strategy"] == "adaptive2d"
        assert result["name"] == "Rough1"
        assert result["setup"] == "Setup1"

    def test_cam_create_operation_echoes_the_geometry_parameter(self):
        """Mock answers the parameter name from the measured map, not from Fusion.

        An agent that branches on ``geometry.parameter`` develops the sequence in mock
        mode, so a replay that omitted it would KeyError on the call it rehearsed.
        """
        result = mock_command(
            "cam_create_operation",
            {
                "setup_name": "Setup1",
                "strategy": "pocket2d",
                "body_name": "Body1",
                "face_indices": [0],
            },
        )

        assert result["geometry"] == {
            "parameter": "pockets",
            "face_indices": [0],
        }

    def test_cam_generate_toolpath(self):
        """The handler's shape: `generated` plus the scope it resolved.

        `toolpath_count` was never a handler key - an agent that read it here got a
        KeyError against Fusion.
        """
        result = mock_command("cam_generate_toolpath", {"setup_name": "Setup1"})

        assert result["generated"] is True
        assert result["scope"] == "setup"
        assert result["setup"] == "Setup1"
        assert "toolpath_count" not in result

    def test_cam_generate_toolpath_names_the_operation_it_was_given(self):
        result = mock_command(
            "cam_generate_toolpath",
            {"setup_name": "Setup1", "operation_name": "Rough1"},
        )

        assert result["scope"] == "operation"
        assert result["operation"] == "Rough1"

    def test_cam_generate_all_reports_the_all_scope(self):
        result = mock_command("cam_generate_toolpath", {"generate_all": True})

        assert result["scope"] == "all"

    def test_cam_post_process(self):
        result = mock_command(
            "cam_post_process",
            {
                "setup_name": "Setup1",
                "post_processor": "grbl",
            },
        )
        # The handler's keys: the folder and the unit word, not a made-up file path.
        assert result["post_processor"] == "grbl"
        assert result["setup"] == "Setup1"
        assert "output_folder" in result
        assert result["units"] == "mm"

    def test_cam_list_setups(self):
        result = mock_command("cam_list_setups")
        assert result["count"] == len(result["setups"]) == 1
        # `{name, operations, is_valid}` per setup, as the handler answers.
        assert set(result["setups"][0]) == {"name", "operations", "is_valid"}

    def test_cam_list_operations(self):
        result = mock_command(
            "cam_list_operations",
            {
                "setup_name": "Setup1",
            },
        )
        assert result["setup"] == "Setup1"
        assert result["count"] == len(result["operations"]) == 2
        assert set(result["operations"][0]) == {"name", "has_toolpath", "is_valid"}

    def test_cam_get_operation_info(self):
        result = mock_command(
            "cam_get_operation_info",
            {
                "setup_name": "Setup1",
                "operation_name": "Face1",
            },
        )
        # The handler's keys: `name`, the flags, the tool, and the operation's own
        # parameters - `strategy`/`tool_diameter` live inside `parameters` live.
        assert result["name"] == "Face1"
        assert set(result) == {
            "name",
            "is_valid",
            "has_toolpath",
            "tool",
            "parameters",
            "ok",
            "mode",
        }
        assert "tool_diameter" in result["parameters"]

    def test_cam_create_setup_answers_fusions_id_like_the_handler(self):
        """The name is the caller's, the id is Fusion's - and both modes answer the id.

        Mock used to echo the name the caller sent, which was the one *value* in the
        rehearsal that met a different one live (`from_solid` -> `solid`).
        """
        result = mock_command(
            "cam_create_setup", {"body_name": "Part1", "stock_mode": "from_solid"}
        )

        assert result["ok"] is True
        assert result["stock_applied"] == {"stock_mode": "solid"}

    @pytest.mark.parametrize(
        "field", ["stock_offset_sides", "stock_offset_top", "stock_offset_bottom"]
    )
    def test_cam_create_setup_refuses_a_non_finite_stock_offset(self, field):
        """The add-in calls ``require_finite`` on all three before any object exists.

        Mock mode accepting ``inf`` reported a setup Fusion would never create —
        and mock mode is where an agent develops the sequence it will replay.
        """
        result = mock_command(
            "cam_create_setup", {"body_name": "Part1", field: float("inf")}
        )
        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert result["hints"], "a refusal without a next step is a dead end"

    @pytest.mark.parametrize(
        "field",
        [
            "tool_number",
            "tool_diameter",
            "tool_length",
            "tool_flutes",
            "stepdown",
            "stepover",
            "feed_rate",
            "spindle_speed",
        ],
    )
    def test_cam_create_operation_refuses_a_non_finite_number(self, field):
        params = {"strategy": "contour2d", field: float("inf")}
        result = mock_command("cam_create_operation", params)
        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"

    def test_cam_create_operation_attaches_a_library_tool_by_number(self):
        """The feature this PR exists for, rehearsed: number 1 is what mock holds."""
        result = mock_command(
            "cam_create_operation",
            {"setup_name": "Setup1", "strategy": "pocket2d", "tool_number": 1},
        )

        assert result["ok"] is True
        assert result["tool"] == {"number": 1, "from_library": True}
        assert "diameter_cm" not in result["tool"], "the diameter is the library's"
        assert "tool_warning" not in result, "a tool arrived, so nothing is missing"

    def test_cam_create_operation_attaches_a_tool_for_a_diameter(self):
        """``tool_diameter`` builds the tool now, so mock mode must not refuse it.

        It used to be refused outright - tool geometry is library-side - and the reply
        now carries the same ``tool`` key the handler answers, because that is the key
        an agent rehearses here and then reads against Fusion.  Rehearsing a refusal
        for a call that works is the drift this test exists to catch.
        """
        params = {"strategy": "contour2d", "tool_diameter": 0.6}
        result = mock_command("cam_create_operation", params)

        assert result["ok"] is True
        assert result["tool"]["diameter_cm"] == 0.6
        assert "tool_warning" not in result
        # No description: the handler's is a read-back from Fusion, so mock promises
        # only the key the handler always answers.
        assert "description" not in result["tool"]

    def test_cam_create_operation_without_a_tool_says_generation_will_fail(self):
        """No tool source is a reply, not a refusal: Fusion's own sentence warns."""
        result = mock_command("cam_create_operation", {"strategy": "contour2d"})

        assert result["ok"] is True
        assert result["tool"] is None
        assert "requires tool to be selected" in result["tool_warning"]

    def test_cam_create_operation_refuses_a_tool_json_and_a_diameter_together(self):
        """One tool, one source: judged from the parameters, so mock refuses too."""
        params = {
            "strategy": "contour2d",
            # Complete, so the *conflict* is what answers: the shape check accepts any
            # non-empty object (Fusion ships tools without a holder), so a partial one
            # would not be refused there.
            "tool_json": build_tool_json(tool_diameter=0.6, description="mine"),
            "tool_diameter": 0.6,
        }
        result = mock_command("cam_create_operation", params)

        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert any("tool_json" in hint for hint in result["hints"])

    def test_cam_create_setup_refuses_an_unknown_operation_type(self):
        """The handler refuses any type outside milling/turning/cutting.

        Mock mode echoed the string back, so a setup that cannot exist read as
        created — and the real refusal matched no hints rule.
        """
        result = mock_command(
            "cam_create_setup", {"body_name": "Part1", "operation_type": "laser"}
        )
        assert result["ok"] is False
        assert result["error_kind"] == "INVALID_INPUT"
        assert any("milling" in hint for hint in result["hints"])

    @pytest.mark.parametrize("operation_type", ["milling", "turning", "cutting"])
    def test_cam_create_setup_accepts_the_three_types(self, operation_type):
        result = mock_command(
            "cam_create_setup", {"body_name": "Part1", "operation_type": operation_type}
        )
        assert result["ok"] is True
        assert result["operation_type"] == operation_type


class TestMockDesignTypeSafety:
    def test_get_design_type(self):
        result = mock_command("get_design_type")
        assert result["design_type"] == "parametric"
        assert result["design_type_id"] == 1
        assert result["mode"] == "mock"

    def test_set_design_type_parametric(self):
        result = mock_command("set_design_type", {"design_type": "parametric"})
        assert result["changed"] is False
        assert result["design_type"] == "parametric"
        assert result["message"] == "Already in parametric mode"

    def test_set_design_type_direct(self):
        result = mock_command("set_design_type", {"design_type": "direct"})
        assert result["changed"] is True
        assert result["design_type"] == "direct"


class TestMockRenameBody:
    def test_rename_body(self):
        result = mock_command(
            "rename_body", {"body_name": "Body1", "new_name": "ShellTop"}
        )
        assert result["renamed"] is True
        assert result["old_name"] == "Body1"
        assert result["new_name"] == "ShellTop"


class TestMockSetJointValue:
    """The mock must resolve the attribute and unit the add-in would.

    It holds no design, so it resolves from value_kind rather than from the
    joint's motion type. Reporting rotationValue/degrees for every kind would
    reproduce, in mock mode, the bug that made slides 57x too short.
    """

    @pytest.mark.parametrize(
        "value_kind,attribute,units",
        [
            (None, "rotationValue", "deg"),
            ("rotation", "rotationValue", "deg"),
            ("slide", "slideValue", "cm"),
            ("primary_slide", "primarySlideValue", "cm"),
            ("secondary_slide", "secondarySlideValue", "cm"),
            ("pitch", "pitchValue", "deg"),
            ("yaw", "yawValue", "deg"),
            ("roll", "rollValue", "deg"),
        ],
    )
    def test_resolves_attribute_and_unit(self, value_kind, attribute, units):
        params = {"value": 2}
        if value_kind is not None:
            params["value_kind"] = value_kind

        result = mock_command("set_joint_value", params)

        assert result["attribute"] == attribute
        assert result["units"] == units

    def test_slide_values_are_not_converted(self):
        result = mock_command("set_joint_value", {"value": 2, "value_kind": "slide"})
        assert result["read_back"] == 2
        assert result["units"] == "cm"


class TestMockFallback:
    def test_unknown_command_returns_warning(self):
        result = mock_command("totally_unknown_command", {"x": 1})
        assert "warning" in result
        assert result["mode"] == "mock"
        assert result["params_received"] == {"x": 1}


#: Every mock handler whose add-in counterpart passes an empty name straight into
#: ``_body_by_name``: the tool, the call that proves it, and the parameters that name
#: nothing.  ``body_name_required_refusal`` is judged from the parameters alone, so mock
#: mode has to answer it or a development run reports work the add-in never does.
EMPTY_BODY_NAME = [
    # ``handler_base._body_by_name`` is shared; each row is one of its call sites.
    ("create_construction_axis", {"method": "edge", "body_name": ""}),
    (
        "create_construction_axis",
        {
            "method": "perpendicular_at_point",
            "body_name": "",
            "face_index": 0,
            "point_one": [0, 0, 0],
        },
    ),
    ("cam_create_setup", {"body_name": ""}),
    ("export_stl", {"body_name": ""}),
    ("export_step", {"body_name": ""}),
    ("rectangular_pattern", {"body_name": ""}),
    ("circular_pattern", {"body_name": ""}),
    ("create_thread", {"body_name": ""}),
    ("draft_faces", {"body_name": "", "angle": 2}),
    ("split_body", {"body_name": ""}),
    ("split_face", {"body_name": ""}),
    ("offset_faces", {"body_name": "", "distance": 0.5}),
    ("scale_body", {"body_name": ""}),
    ("rename_body", {"body_name": ""}),
    ("move_body", {"body_name": ""}),
    ("get_physical_properties", {"body_name": ""}),
    ("set_color", {"body_name": ""}),
    ("thicken_surface", {"body_name": "", "thickness": 0.2}),
    ("ruled_surface", {"body_name": "", "edge_index": 0}),
    ("trim_surface", {"body_name": ""}),
    ("create_flange", {"body_name": ""}),
    ("create_bend", {"body_name": ""}),
    ("flat_pattern", {"body_name": ""}),
    ("unfold", {"body_name": ""}),
    # The same lookup under the tool's own parameter name.
    ("boolean_operation", {"target_body": "", "tool_body": "Body2"}),
    ("boolean_operation", {"target_body": "Body1", "tool_body": ""}),
    ("project_geometry", {"source_name": ""}),
    ("stitch_surfaces", {"body_names": ["Body1", ""]}),
    ("set_appearance", {"target_name": "", "target_type": "body"}),
    ("set_appearance", {"target_name": "", "target_type": "face"}),
    ("extrude", {"target_body": "", "operation": "cut"}),
    ("revolve", {"target_body": "", "operation": "cut"}),
    ("sweep", {"target_body": "", "operation": "cut"}),
    ("loft", {"target_body": "", "operation": "cut"}),
]


@pytest.mark.parametrize(
    ("command", "params"), EMPTY_BODY_NAME, ids=[c for c, _p in EMPTY_BODY_NAME]
)
def test_an_empty_body_name_is_refused(command, params):
    """``move_body({"body_name": ""})`` used to answer ``ok: true`` here.

    ``body_name`` is a required string with no ``minLength``, so ``""`` passes the
    schema gate and reaches both modes; the add-in refuses it in ``_body_by_name``
    before Fusion is asked, and a mock that answered would teach a sequence real mode
    rejects.
    """
    refused = mock_command(command, params)

    assert refused["ok"] is False
    assert refused["error_kind"] == "INVALID_INPUT"
    assert refused["error_message"] == "A body name is required"
    assert refused["hints"] == [
        "Pass a body name; get_scene_info lists the bodies in this design."
    ]


def _plate_faces() -> list[FakeFace]:
    """A top and a bottom face: enough for shell, hole and offset_faces."""
    return [
        FakeFace(
            normal=(0.0, 0.0, 1.0),
            bounding_box=FakeBoundingBox((0.0, 0.0, 2.0), (10.0, 10.0, 2.0)),
        ),
        FakeFace(
            normal=(0.0, 0.0, -1.0),
            bounding_box=FakeBoundingBox((0.0, 0.0, 0.0), (10.0, 10.0, 0.0)),
        ),
    ]


def _parity_sheet_metal_design() -> FakeDesign:
    """A strip with a bend wall first, two flat faces, and a bend-line sketch."""
    faces = [FakeFace(planar=False), FakeFace(planar=True), FakeFace(planar=True)]
    body = FakeBody("Bracket", faces=FakeCollection(faces))
    sketch = FakeSketch(name="Sketch1")
    sketch.sketchCurves.sketchLines.addByTwoPoints(
        FakePoint3D(4, 0, 0), FakePoint3D(4, 4, 0)
    )
    return FakeDesign(bodies=[FakeBody("DecoyBody"), body], sketches=[sketch])


def _parity_sketch() -> FakeSketch:
    """Four lines: enough for every curve-indexed sketch command."""
    sketch = FakeSketch(name="Sketch1")
    for row in range(4):
        sketch.sketchCurves.sketchLines.addByTwoPoints(
            FakePoint3D(0.0, float(row), 0.0),
            FakePoint3D(1.0, float(row), 0.0),
        )
    return sketch


def _parity_joint_design() -> FakeDesign:
    """Two components, one body each, so a joint can be built from their faces."""
    design = FakeDesign(features=0)
    for name in ("A", "B"):
        body = FakeBody(f"{name}Body", faces=FakeCollection([FakeFace()]))
        design.rootComponent.occurrences.add(
            FakeOccurrence(FakeComponent(name, [body]))
        )
    return design


def _parity_rigid_group_design() -> FakeDesign:
    design = FakeDesign(features=0)
    for name in ("Left", "Right"):
        design.rootComponent.occurrences.add(FakeOccurrence(FakeComponent(name)))
    return design


def _parity_interference_design() -> FakeDesign:
    design = FakeDesign(features=0)
    for name in ("Base", "Lid"):
        design.rootComponent.occurrences.add(
            FakeOccurrence(FakeComponent(name, [FakeBody(f"{name}Body")]))
        )
    return design


def _parity_measure_app():
    """The only thing the measure handlers read on the app is measureManager."""
    return type("FakeApp", (), {"measureManager": FakeMeasureManager()})()


def _parity_appearance_app() -> FakeApplication:
    app = FakeApplication()
    app.materialLibraries = FakeMaterialLibraries(
        [
            FakeMaterialLibrary(
                "Fusion Appearance Library", [FakeAppearance("Steel - Satin")]
            )
        ]
    )
    return app


@pytest.fixture
def parity_handler(bound_handler):
    """A bound handler whose fake design can run each reply-key parity case."""

    def factory(command):
        if command in ("draft_faces", "split_body", "split_face"):
            bodies = [
                FakeBody("Block", faces=FakeCollection([FakeFace()])),
                FakeBody("Tool", faces=FakeCollection([FakeFace()])),
            ]
            return bound_handler(FakeDesign(bodies=bodies))
        if command in ("extrude", "revolve"):
            return bound_handler(
                FakeDesign(sketches=[FakeSketch(name="Sketch1", profile_count=1)])
            )
        if command == "sweep":
            path = FakeSketch(name="Path", profile_count=0)
            path.sketchCurves.sketchLines.addByTwoPoints(
                FakePoint3D(0, 0, 0), FakePoint3D(5, 0, 0)
            )
            return bound_handler(
                FakeDesign(sketches=[FakeSketch(name="Sketch1", profile_count=1), path])
            )
        if command == "loft":
            return bound_handler(
                FakeDesign(
                    sketches=[
                        FakeSketch(name="Sketch1", profile_count=1),
                        FakeSketch(name="Sketch2", profile_count=1),
                    ]
                )
            )
        if command in ("fillet", "chamfer"):
            body = body_with_edges(
                "Plate",
                [
                    ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0)),
                    ((1.0, 0.0, 0.0), (1.0, 1.0, 0.0)),
                ],
            )
            return bound_handler(FakeDesign(bodies=[body]))
        if command in ("shell", "create_hole"):
            faces = _plate_faces()
            body = FakeBody("Plate", faces=FakeCollection(faces))
            return bound_handler(FakeDesign(bodies=[FakeBody("DecoyBody"), body]))
        if command == "thicken_surface":
            body = FakeBody(
                "Surface",
                faces=FakeCollection([FakeFace(planar=True), FakeFace(planar=False)]),
            )
            return bound_handler(FakeDesign(bodies=[FakeBody("DecoyBody"), body]))
        if command == "offset_faces":
            body = FakeBody("Box", faces=FakeCollection(_plate_faces()))
            return bound_handler(FakeDesign(bodies=[body]))
        if command in ("rectangular_pattern", "circular_pattern"):
            return bound_handler(FakeDesign(bodies=[FakeBody("Plate")]))
        if command in ("rename_body", "move_body"):
            return bound_handler(FakeDesign(bodies=[FakeBody("Body1")]))
        if command == "create_box_parametric":
            return bound_handler(FakeDesign(bodies=[]))
        if command in ("mirror", "scale_body"):
            return bound_handler(FakeDesign(bodies=[FakeBody("Bracket")]))
        if command == "create_thread":
            info = FakeThreadInfo.create(
                False, False, "ISO Metric profile", "M10x1.5", "6g", True
            )
            face = FakeFace(
                normal=(0.0, 0.0, 1.0), planar=False, radius=info.majorDiameter / 2
            )
            body = FakeBody("Body1", faces=FakeCollection([face]))
            return bound_handler(FakeDesign(bodies=[body]))
        if command == "boolean_operation":
            return bound_handler(
                FakeDesign(bodies=[FakeBody("Target"), FakeBody("Tool")])
            )
        if command == "patch_surface":
            return bound_handler(
                FakeDesign(sketches=[FakeSketch(name="Boundary", profile_count=1)])
            )
        if command == "stitch_surfaces":
            return bound_handler(
                FakeDesign(bodies=[FakeBody("SurfaceA"), FakeBody("SurfaceB")])
            )
        if command == "ruled_surface":
            sketch = FakeSketch(name="Sketch1")
            body = body_with_edges(
                "Body1",
                [
                    ((0.0, 0.0, 0.0), (0.0, 10.0, 0.0)),
                    ((0.0, 10.0, 0.0), (10.0, 10.0, 0.0)),
                ],
            )
            return bound_handler(FakeDesign(bodies=[body], sketches=[sketch]))
        if command == "trim_surface":
            tool = FakeBody("Cutter")
            surf = FakeBody("Surf1")
            design = FakeDesign(bodies=[FakeBody("DecoyBody"), surf, tool])
            design.rootComponent.features.trimFeatures.cell_bodies = [
                FakeBRepCell(FakeBody("Cell0"), owner=surf),
                FakeBRepCell(FakeBody("Cell1"), owner=surf),
            ]
            return bound_handler(design)
        if command in ("suppress_feature", "unsuppress_feature"):
            return bound_handler(FakeDesign(features=2))
        if command == "create_base_flange":
            design = FakeDesign(sketches=[FakeSketch(name="Sketch1", profile_count=1)])
            return bound_handler(design)
        if command == "create_flange":
            body = body_with_edges(
                "Bracket",
                [
                    ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0)),
                    ((1.0, 0.0, 0.0), (2.0, 0.0, 0.0)),
                ],
            )
            return bound_handler(FakeDesign(bodies=[FakeBody("DecoyBody"), body]))
        if command in ("create_bend", "flat_pattern", "unfold"):
            return bound_handler(_parity_sheet_metal_design())
        if command in (
            "create_box",
            "create_cylinder",
            "create_sphere",
            "create_torus",
        ):
            return bound_handler(FakeDesign(features=0))
        if command == "create_sketch":
            return bound_handler(FakeDesign(features=0))
        if command in (
            "draw_rectangle",
            "draw_circle",
            "draw_circles",
            "draw_line",
            "draw_arc",
            "draw_spline",
            "create_polygon",
            "add_constraint",
            "add_dimension",
            "offset_curve",
            "trim_curve",
            "extend_curve",
        ):
            return bound_handler(FakeDesign(sketches=[_parity_sketch()]))
        if command == "set_design_type":
            return bound_handler(FakeDesign(features=2))
        if command == "create_component":
            return bound_handler(FakeDesign(features=0))
        if command in ("add_joint", "create_as_built_joint"):
            return bound_handler(_parity_joint_design())
        if command == "create_rigid_group":
            return bound_handler(_parity_rigid_group_design())
        if command in ("measure_distance", "measure_angle"):
            return bound_handler(
                FakeDesign(features=0, bodies=[FakeBody("A"), FakeBody("B")]),
                app=_parity_measure_app(),
            )
        if command == "create_section_analysis":
            return bound_handler(FakeDesign(features=0, bodies=[FakeBody("Body1")]))
        if command == "check_interference":
            return bound_handler(_parity_interference_design())
        if command == "set_appearance":
            return bound_handler(
                FakeDesign(features=0, bodies=[FakeBody("Body1")]),
                app=_parity_appearance_app(),
            )
        if command in (
            "get_parameters",
            "create_parameter",
            "export_f3d",
            "delete_all",
        ):
            return bound_handler(FakeDesign(features=2))
        raise AssertionError(f"no parity fixture for {command}")

    return factory


@pytest.mark.parametrize(
    ("command", "params"),
    [
        pytest.param(
            "draft_faces",
            {"body_name": "Block", "angle": 2, "face_selection": "all"},
            id="draft-faces",
        ),
        pytest.param("split_body", {"body_name": "Block"}, id="split-body-plane"),
        pytest.param(
            "split_body",
            {"body_name": "Block", "splitting_body": "Tool"},
            id="split-body-tool",
        ),
        # A splitting_body wins without the handler reading splitting_plane.
        pytest.param(
            "split_body",
            {
                "body_name": "Block",
                "splitting_body": "Tool",
                "splitting_plane": "zz",
            },
            id="split-body-ignores-plane",
        ),
        pytest.param("split_face", {"body_name": "Block"}, id="split-face"),
        ("extrude", {"height": 2.0, "sketch_name": "Sketch1"}),
        ("revolve", {"angle": 90, "sketch_name": "Sketch1"}),
        (
            "sweep",
            {
                "profile_index": 0,
                "path_sketch_name": "Path",
                "sketch_name": "Sketch1",
            },
        ),
        ("loft", {"profile_sketch_names": ["Sketch1", "Sketch2"]}),
        ("fillet", {"radius": 0.5, "body_name": "Plate"}),
        ("chamfer", {"distance": 0.2, "body_name": "Plate"}),
        (
            "shell",
            {"thickness": 0.2, "body_name": "Plate", "face_selection": "top"},
        ),
        ("mirror", {"mirror_plane": "xy", "body_name": "Bracket"}),
        ("create_hole", {"diameter": 0.5, "depth": 1.0, "body_name": "Plate"}),
        ("create_thread", {"body_name": "Body1", "face_index": 0}),
        ("scale_body", {"body_name": "Bracket", "scale": 2.0}),
        (
            "scale_body",
            {
                "body_name": "Bracket",
                "scale": 1.0,
                "scale_x": 2.0,
                "scale_y": 3.0,
                "scale_z": 4.0,
            },
        ),
        (
            "boolean_operation",
            {"target_body": "Target", "tool_body": "Tool", "operation": "cut"},
        ),
        ("patch_surface", {"sketch_name": "Boundary"}),
        (
            "stitch_surfaces",
            {"body_names": ["SurfaceB", "SurfaceA"], "tolerance": 0.05},
        ),
        (
            "thicken_surface",
            {"body_name": "Surface", "thickness": 0.2},
        ),
        (
            "ruled_surface",
            {
                "body_name": "Body1",
                "edge_index": 0,
                "distance": 2.5,
                "rule_type": "tangent",
            },
        ),
        (
            "trim_surface",
            {"body_name": "Surf1", "keep_cells": [0], "tool_name": "Cutter"},
        ),
        ("create_base_flange", {"sketch_name": "Sketch1"}),
        (
            "create_flange",
            {"body_name": "Bracket", "edge_index": 1, "distance": 2.5},
        ),
        (
            "create_bend",
            {
                "body_name": "Bracket",
                "stationary_face_index": 1,
                "bend_line_sketch": "Sketch1",
                "angle": 30,
            },
        ),
        ("flat_pattern", {"body_name": "Bracket"}),
        ("unfold", {"body_name": "Bracket", "bend_indices": [2]}),
        ("suppress_feature", {"feature_name": "Feature1"}),
        ("unsuppress_feature", {"feature_name": "Feature1"}),
        (
            "offset_faces",
            {"body_name": "Box", "distance": 0.2, "face_selection": "top"},
        ),
        (
            "rectangular_pattern",
            {
                "body_name": "Plate",
                "x_count": 2,
                "x_spacing": 1.0,
                "y_count": 2,
                "y_spacing": 1.0,
            },
        ),
        (
            "circular_pattern",
            {"body_name": "Plate", "count": 3, "axis": "z", "total_angle": 360},
        ),
        ("rename_body", {"body_name": "Body1", "new_name": "Renamed"}),
        ("move_body", {"body_name": "Body1", "x": 1.0, "y": 2.0, "z": 3.0}),
        ("create_box_parametric", {"length": 2.0, "width": 1.0, "height": 0.5}),
        ("create_box", {"length": 10, "width": 5, "height": 3}),
        ("create_cylinder", {"radius": 2, "height": 8}),
        ("create_sphere", {"radius": 3}),
        ("create_torus", {"major_radius": 5, "minor_radius": 1}),
        ("create_sketch", {"plane": "yz"}),
        (
            "draw_rectangle",
            {"width": 2.0, "height": 1.0, "sketch_name": "Sketch1"},
        ),
        ("draw_circle", {"radius": 1.0, "sketch_name": "Sketch1"}),
        (
            "draw_line",
            {
                "start_x": 0.0,
                "start_y": 0.0,
                "end_x": 1.0,
                "end_y": 0.0,
                "sketch_name": "Sketch1",
            },
        ),
        (
            "draw_arc",
            {
                "center_x": 0.0,
                "center_y": 0.0,
                "start_x": 1.0,
                "start_y": 0.0,
                "sweep_angle": 90.0,
                "sketch_name": "Sketch1",
            },
        ),
        (
            "draw_spline",
            {
                "spline_type": "fit_points",
                "points": [[0.0, 0.0], [1.0, 1.0]],
                "sketch_name": "Sketch1",
            },
        ),
        (
            "create_polygon",
            {"sides": 4, "radius": 1.0, "sketch_name": "Sketch1"},
        ),
        (
            "draw_circles",
            {
                "count": 2,
                "radius": 1.0,
                "spacing": 2.0,
                "sketch_name": "Sketch1",
            },
        ),
        (
            "add_constraint",
            {
                "constraint_type": "coincident",
                "entity_one": 0,
                "entity_two": 1,
                "sketch_name": "Sketch1",
            },
        ),
        (
            "add_dimension",
            {
                "dimension_type": "distance",
                "value": 5.0,
                "entity_one": 0,
                "entity_two": 1,
                "sketch_name": "Sketch1",
            },
        ),
        (
            "offset_curve",
            {
                "curve_index": 0,
                "offset_distance": 0.5,
                "sketch_name": "Sketch1",
            },
        ),
        (
            "trim_curve",
            {
                "curve_index": 0,
                "point_x": 0.5,
                "point_y": 0.0,
                "sketch_name": "Sketch1",
            },
        ),
        (
            "extend_curve",
            {
                "curve_index": 0,
                "point_x": 0.5,
                "point_y": 0.0,
                "sketch_name": "Sketch1",
            },
        ),
        ("create_component", {"name": "Bracket"}),
        (
            "add_joint",
            {
                "component_one": "A",
                "component_two": "B",
                "joint_type": "slider",
                "body_one": "ABody",
                "face_one": 0,
                "body_two": "BBody",
                "face_two": 0,
                "axis": "z",
            },
        ),
        (
            "create_as_built_joint",
            {"component_one": "A", "component_two": "B", "joint_type": "rigid"},
        ),
        ("create_rigid_group", {"component_names": ["Left", "Right"]}),
        ("measure_distance", {"entity_one": "A", "entity_two": "B"}),
        ("measure_angle", {"entity_one": "A", "entity_two": "B"}),
        ("create_section_analysis", {"plane": "xz", "offset": 2.0}),
        ("check_interference", {"component_names": ["Base", "Lid"]}),
        (
            "set_appearance",
            {"target_name": "Body1", "appearance_name": "Steel - Satin"},
        ),
        ("get_parameters", {}),
        (
            "create_parameter",
            {"name": "plate_width", "value": 42, "unit": "mm"},
        ),
        ("export_f3d", {"file_path": "out.f3d"}),
        ("delete_all", {}),
        ("set_design_type", {"design_type": "parametric"}),
    ],
)
def test_mock_reply_keys_are_the_add_in_keys(parity_handler, command, params):
    """Every mock reply in this table answers the add-in's keys.

    The key set is read off the handler, not from a literal mock could share: the
    handler runs against a fake design and mock runs the same params, so a renamed
    or dropped key on either side fails here rather than in a rehearsal.
    """
    handler = parity_handler(command)
    add_in_reply = getattr(handler, command)(**params)
    mock_reply = mock_command(command, params)

    assert set(mock_reply) - _ENVELOPE_KEYS == set(add_in_reply)


@pytest.mark.parametrize("joint_type", rules.JOINT_TYPES)
def test_mock_add_joint_reports_the_handlers_motion_and_directions(
    parity_handler, joint_type
):
    """Every motion type's class and direction keys match the add-in's reply."""
    handler = parity_handler("add_joint")
    params = {
        "component_one": "A",
        "component_two": "B",
        "joint_type": joint_type,
        "body_one": "ABody",
        "face_one": 0,
        "body_two": "BBody",
        "face_two": 0,
        "axis": "z",
    }

    add_in_reply = handler.add_joint(**params)
    mock_reply = mock_command("add_joint", params)

    assert mock_reply["motion"] == add_in_reply["motion"]
    assert set(mock_reply["directions"]) == set(add_in_reply["directions"])
    assert (mock_reply["axis_world"] is None) == (add_in_reply["axis_world"] is None)


def test_mock_revolve_omits_the_snapped_branch_as_a_recorded_divergence(bound_handler):
    """The snapped branch's two keys need the sketch frame mock does not model.

    An offset sketch plane makes the add-in snap the axis and add
    axis_snapped_to_sketch_plane and note; mock echoes the requested axis and the
    omission is recorded in MOCK_DIVERGENCES rather than left to look like parity.
    """
    sketch = FakeSketch(transform=xy_sketch_at(-2.0), profile_count=1)
    handler = bound_handler(FakeDesign(sketches=[sketch]))
    # axis_direction_x defaults to 1, so y=1 is a diagonal (non-world-aligned) axis.
    params = {"angle": 90, "sketch_name": "Sketch1", "axis_direction_y": 1}

    add_in_reply = handler.revolve(**params)
    mock_reply = mock_command("revolve", params)

    assert "axis_snapped_to_sketch_plane" in add_in_reply
    assert "note" in add_in_reply
    assert set(mock_reply) - _ENVELOPE_KEYS == set(add_in_reply) - {
        "axis_snapped_to_sketch_plane",
        "note",
    }


@pytest.mark.parametrize(
    ("command", "params"),
    [
        # body_name is unused on this branch: two points, not a body edge.
        (
            "create_construction_axis",
            {
                "method": "two_points",
                "point_one": [0, 0, 0],
                "point_two": [1, 0, 0],
                "body_name": "",
            },
        ),
        # An empty splitting_body means "cut with the plane", not "look up nothing".
        ("split_body", {"body_name": "Body1", "splitting_body": ""}),
        # The same for trim_surface's tool_name: tool_plane answers instead.
        (
            "trim_surface",
            {"body_name": "Body1", "tool_name": "", "tool_plane": "xy"},
        ),
        # _body_or_index: an empty body_name means "use body_index", never a lookup.
        ("fillet", {"body_name": "", "edge_selection": "all", "radius": 0.5}),
    ],
    ids=["unused-branch", "splitting-body", "trim-tool-name", "body-or-index"],
)
def test_an_empty_name_the_handler_does_not_look_up_is_not_refused(command, params):
    """The check is the lookup's: an empty name a caller may use is not refused."""
    assert mock_command(command, params)["ok"] is True


def test_cam_create_operation_promises_no_description_for_a_supplied_tool():
    """The handler reads the tool back and may answer ``{}``: promise no more.

    It used to answer ``{"description": "flat end mill"}`` for any ``tool_json`` -
    invented for a ball-nose, and absent live when Fusion declines to describe the
    tool - so a rehearsal indexing that key broke against Fusion.
    """
    params = {
        "strategy": "pocket2d",
        "tool_json": build_tool_json(tool_diameter=0.8, description="8mm ball"),
    }
    result = mock_command("cam_create_operation", params)

    assert result["ok"] is True
    assert result["tool"] == {}


class TestMockListFaces:
    """The face list a caller rehearses, in the shape the handler returns."""

    def test_a_planar_face_carries_a_normal_and_a_curved_one_does_not(self):
        """Only a planar face has a ``normal``; mock must not invent one for the others.

        A rehearsal that reads ``faces[i]["normal"]`` on every entry would break live,
        which is the drift mock mode exists to prevent.
        """
        faces = mock_command("list_faces", {"body_name": "Body1"})["faces"]

        assert faces[0]["is_planar"] is True
        assert faces[0]["normal"] == [0.0, 0.0, 1.0]
        assert faces[1]["is_planar"] is False
        assert "normal" not in faces[1]

    def test_the_limit_is_honoured_and_count_stays_the_real_total(self):
        """``count`` is the body's total and ``truncated`` says the list was clipped."""
        result = mock_command("list_faces", {"body_name": "Body1", "limit": 1})

        assert len(result["faces"]) == 1
        assert result["count"] == 2
        assert result["truncated"] is True


@pytest.mark.parametrize(("limit", "expected"), [(None, 2), (0, 1), (1, 1)])
def test_the_mock_list_tools_floor_the_limit_like_the_handler(limit, expected):
    """``None`` -> the default, ``0`` -> one, in both mock list tools.

    ``0`` used to mean 200 here (`or 200` swallowed it) while the handler floored it to
    one, so the same call rehearsed a different list than Fusion would return.
    """
    params = {} if limit is None else {"limit": limit}

    assert len(mock_command("list_faces", params)["faces"]) == expected
    assert len(mock_command("list_edges", params)["edges"]) == expected
