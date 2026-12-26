"""The ways sites other than YouTube describe their lists."""

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import ExtractorError

from .ovmtest import OvmListIE, OvmVideoIE


class OvmOtherIE(InfoExtractor):
    """A second site, which also calls a video "aaa1"."""
    _VALID_URL = r"(?P<root>http://127\.0\.0\.1:\d+)/other/(?P<id>\w+)"

    def _real_extract(self, url):
        root, vid = self._match_valid_url(url).group("root", "id")
        info = self._download_json(f"{root}/api/video/ddd4", vid)
        return dict(info, id=vid, title="Another site's video")


class OvmBareIE(InfoExtractor):
    """A list of plain links: no ids, no titles, no lengths."""
    _VALID_URL = r"(?P<root>http://127\.0\.0\.1:\d+)/bare/(?P<id>\w+)"

    def _real_extract(self, url):
        root, lid = self._match_valid_url(url).group("root", "id")
        data = self._download_json(f"{root}/api/list/{lid}", lid)
        return self.playlist_result(
            [self.url_result(f"{root}/watch/{e['id']}") for e in data["entries"]], lid, "Bare")


class OvmCutIE(InfoExtractor):
    """A list whose second page can't be loaded."""
    _VALID_URL = r"(?P<root>http://127\.0\.0\.1:\d+)/cut/(?P<id>\w+)"

    def _real_extract(self, url):
        root, lid = self._match_valid_url(url).group("root", "id")

        def pages():
            yield self.url_result(f"{root}/watch/aaa1", OvmVideoIE, "aaa1", "First")
            yield self.url_result(f"{root}/watch/bbb2", OvmVideoIE, "bbb2", "Second")
            raise ExtractorError("Unable to download page 2: HTTP Error 500", expected=True)
        return self.playlist_result(pages(), lid, "Cut")


class OvmShelfIE(InfoExtractor):
    """A user's page that lists playlists."""
    _VALID_URL = r"(?P<root>http://127\.0\.0\.1:\d+)/shelf/(?P<id>\w+)"

    def _real_extract(self, url):
        root, lid = self._match_valid_url(url).group("root", "id")
        return self.playlist_result(
            [self.url_result(f"{root}/list/{lid}", OvmListIE, lid, "My: mix")], lid, "Shelf")


class OvmPostIE(InfoExtractor):
    """One page with several videos on it."""
    _VALID_URL = r"(?P<root>http://127\.0\.0\.1:\d+)/post/(?P<id>\w+)"

    def _real_extract(self, url):
        root, lid = self._match_valid_url(url).group("root", "id")
        data = self._download_json(f"{root}/api/list/{lid}", lid)
        return self.playlist_result(
            [self._download_json(f"{root}/api/video/{e['id']}", lid) for e in data["entries"]],
            lid, "Post")


class OvmIndexIE(InfoExtractor):
    """Plain links to files that all have the same name."""
    _VALID_URL = r"(?P<root>http://127\.0\.0\.1:\d+)/index/(?P<id>\w+)"

    def _real_extract(self, url):
        root, vid = self._match_valid_url(url).group("root", "id")
        info = self._download_json(f"{root}/api/video/{vid}", vid)
        return dict(info, id="index", title="index", extractor_key="Generic")
