import unittest
from copy import deepcopy

from jlc_design_gate.redraw import check


class TestRedraw(unittest.TestCase):
    def setUp(self):
        self.page = dict(projectId="p", schematicUuid="s", pageUuid="uuid", pageName="P1", frameId="f")
        self.snapshot = dict(page=self.page, components={"U1": "gge1"}, objects={
            "f": {"kind": "sheet"}, "w": {"kind": "wire"},
            "u": dict(kind="component", componentType="part", pcbLinked=True, designator="U1", uniqueId="gge1")})
        self.plan = dict(before=self.snapshot, target=self.page.copy(), grid=[1, 0, 0],
                         titleBox=[10, 10, 30, 20], operations=[])

    def test_existing_page_and_link(self):
        self.plan["operations"] = [dict(op="remove", id="w"), dict(op="wire", points=[[2, 2], [2, 5]])]
        reopened = deepcopy(self.snapshot)
        del reopened["objects"]["w"]
        self.assertTrue(check(self.plan, reopened)["passed"])
        for field in ("pageName", "pageUuid", "frameId"):
            after = deepcopy(reopened)
            after["page"][field] = "changed"
            self.assertFalse(check(self.plan, after)["passed"])
        after = deepcopy(reopened)
        after["components"]["U1"] = "gge2"
        self.assertFalse(check(self.plan, after)["passed"])

    def test_reject_before_writing(self):
        for op in [dict(op="createSchematicPage"), dict(op="deleteSchematicPage"), dict(op="remove", id="f"),
                   dict(op="remove", id="u"), dict(op="remove", id="unknown"),
                   dict(op="wire", points=[[1, 1], [2, 2]]), dict(op="wire", points=[[0.1, 2], [3, 2]]),
                   dict(op="wire", points=[[0, 15], [35, 15]]),
                   dict(op="add", designator="R1", libraryUuid="lib", bbox=[0, 0, 2, 2])]:
            with self.subTest(op=op):
                self.plan["operations"] = [op]
                self.assertFalse(check(self.plan)["passed"])

    def test_obsolete_component_and_replacement(self):
        self.plan["operations"] = [dict(op="replace", designator="U1", uniqueId="gge1", name="new",
                                        libraryUuid="lib", bbox=[0, 0, 2, 2])]
        self.assertTrue(check(self.plan, self.snapshot)["passed"])
        self.snapshot["objects"]["u"]["pcbLinked"] = False
        self.plan["operations"] = [dict(op="remove", id="u")]
        after = deepcopy(self.snapshot)
        after["components"] = {}
        del after["objects"]["u"]
        self.assertTrue(check(self.plan, after)["passed"])
