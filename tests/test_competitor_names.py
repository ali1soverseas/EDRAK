"""A competitor stored as "Name (ABBR)" is recognised by either form."""

import pytest

from edrak.agents.competitor_intelligence.sources import is_official, judge, split_abbreviation

AMD = "Advanced Micro Devices (AMD)"


def page(url, text):
    return {"url": url, "title": "", "text": text * 20}


@pytest.mark.parametrize("named", ["AMD", "Advanced Micro Devices"])
def test_either_form_names_the_competitor(named):
    result = page("https://news.example.com/a", f"{named} ships a new inference accelerator. ")
    assert judge(result, AMD) == (True, "relevant")


def test_own_site_is_official():
    assert is_official("https://www.amd.com/en/products", AMD)


def test_short_abbreviation_must_be_a_whole_word():
    result = page("https://news.example.com/a", "The farm warms up in spring. ")
    assert not judge(result, "Acme Robotic Machines (ARM)")[0]


@pytest.mark.parametrize("name", ["Apple (US)", "Meta (formerly Facebook)", "Intel"])
def test_other_brackets_are_not_abbreviations(name):
    assert split_abbreviation(name) == (name, "")
