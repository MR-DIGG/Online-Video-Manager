"""Teaches gallery-dl a pretend site whose posts hold several videos."""

from gallery_dl.extractor.common import Extractor, Message


class OvmPostExtractor(Extractor):
    category = "ovm"
    subcategory = "post"
    root = "http://127.0.0.1"
    pattern = r"(http://127\.0\.0\.1:\d+)/page/(numbered|plain)/(\w+)"

    def items(self):
        root, how, _ = self.groups
        yield Message.Directory, "", {"title": "A post", "id": 77}
        for n, vid in enumerate(("aaa1", "bbb2", "ccc3"), 1):
            data = {"title": "A post", "id": 77, "filename": f"{vid}-180", "extension": "mp4"}
            if how == "numbered":
                data["num"] = n
            yield Message.Url, f"{root}/file/{vid}-180.mp4", data
