from voxdom.brain.sites import new_url, search_url


def test_search_urls():
    assert search_url('youtube "drake trophies"') == "https://www.youtube.com/results?search_query=drake+trophies"
    assert search_url('leetcode "426"') == "https://leetcode.com/problemset/?search=426"
    assert search_url('arxiv "halting problem"') == "https://arxiv.org/search/?query=halting+problem&searchtype=all"
    assert search_url('"soup recipe"') == "https://www.google.com/search?q=soup+recipe"
    assert search_url("soup recipe") == "https://www.google.com/search?q=soup+recipe"
    assert search_url('Twitter "voxdom"') == "https://x.com/search?q=voxdom"
    assert search_url('example.org "pricing"') == "https://www.google.com/search?q=site%3Aexample.org+pricing"
    assert search_url("") is None


def test_new_urls():
    assert new_url('"google doc"') == "https://docs.new"
    assert new_url("a new spreadsheet") == "https://sheets.new"
    assert new_url("slides") == "https://slides.new"
    assert new_url("rocket") is None
