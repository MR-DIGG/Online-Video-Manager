"""Teaches yt-dlp a pretend video site, served by tests/test_downloads_site.py."""

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import ExtractorError


class OvmVideoIE(InfoExtractor):
    _VALID_URL = r"(?P<root>http://127\.0\.0\.1:\d+)/watch/(?P<id>\w+)"

    def _real_extract(self, url):
        root, vid = self._match_valid_url(url).group("root", "id")
        info = self._download_json(f"{root}/api/video/{vid}", vid)
        if info.get("error"):
            raise ExtractorError(info["error"], expected=True)
        return info


class OvmListIE(InfoExtractor):
    _VALID_URL = r"(?P<root>http://127\.0\.0\.1:\d+)/list/(?P<id>\w+)"

    def _real_extract(self, url):
        root, lid = self._match_valid_url(url).group("root", "id")
        data = self._download_json(f"{root}/api/list/{lid}", lid)
        return self.playlist_result(
            [self.url_result(f"{root}/watch/{e['id']}", OvmVideoIE, e["id"], e["title"],
                             duration=e["duration"]) for e in data["entries"]],
            lid, data["title"])
