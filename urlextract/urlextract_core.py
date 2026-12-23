#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
urlextract_core.py - file with definition of URLExtract class and urlextract cli

.. Created on 2016-07-29
.. Licence MIT
.. codeauthor:: Jan Lipovský <janlipovsky@gmail.com>, janlipovsky.cz
.. contributors: https://github.com/lipoja/URLExtract/graphs/contributors
"""

from argparse import Namespace
import functools
import ipaddress
import logging
import re
import socket
from typing import Set, Iterable, Tuple, List, Union, NoReturn, Generator
import string
import sys
from collections import OrderedDict
from datetime import datetime, timedelta

import uritools  # type: ignore

from urlextract.cachefile import CacheFile, CacheFileError

# version of URLExtract (do not forget to change it in setup.py as well)
__version__ = "1.10.0"

# default value for maximum count of processed URLs by find_url
DEFAULT_LIMIT = 10000


class URLExtract(CacheFile):
    """
    Class for finding and extracting URLs from given string.

    **Examples:**

    .. code-block:: python

        from urlextract import URLExtract

        extractor = URLExtract()
        urls = extractor.find_urls("Let's have URL example.com example.")
        print(urls) # prints: ['example.com']

        # Another way is to get a generator over found URLs in text:
        for url in extractor.gen_urls(example_text):
            print(url) # prints: ['example.com']

        # Or if you want to just check if there is at least one URL in text:
        if extractor.has_urls(example_text):
            print("Given text contains some URL")
    """

    # compiled regexp for naive validation of host name
    _hostname_re = re.compile(r"^([a-zA-Z0-9]|[a-zA-Z0-9][a-zA-Z0-9\-]*[a-zA-Z0-9])$")

    # list of enclosure of URL that should be removed
    _enclosure = {
        ("(", ")"),
        ("{", "}"),
        ("[", "]"),
        ('"', '"'),
        ("\\", "\\"),
        ("'", "'"),
        ("`", "`"),
    }

    _ipv4_tld = [".{}".format(ip) for ip in reversed(range(256))]
    _ignore_list: Set[str] = set()
    _permit_list: Set[str] = set()

    _limit = DEFAULT_LIMIT

    def __init__(
        self,
        extract_email=False,
        cache_dns=True,
        extract_localhost=True,
        limit=DEFAULT_LIMIT,
        allow_mixed_case_hostname=True,
        **kwargs,  # noqa E999
    ):
        """
        Initialize function for URLExtract class.
        Tries to get cached TLDs, if cached file does not exist it will try
        to download new list from IANA and save it to cache file.

        :param bool extract_email: True if we want to extract email from text.
            Disabled by default
        :param bool cache_dns: True replaces socket DNS lookup with caching
            equivalent provided by dnspython.
            Enabled by default
        :param bool extract_localhost: True if we want to extract 'localhost'
            as URL from text.
            Enabled by default
        :param int limit: maximum count of processed URLs by find_url function
            default value defined as global variable DEFAULT_LIMIT
        :param bool allow_mixed_case_hostname: True if hostname can contain mixed case letters
            (upper-case and lower-case).
            Disabled by default
        """
        super(URLExtract, self).__init__(**kwargs)

        self._tlds_re = None
        self._extract_localhost = extract_localhost
        self._extract_email = extract_email
        self._cache_dns = cache_dns
        self._limit = limit
        self._allow_mixed_case_hostname = allow_mixed_case_hostname
        self._reload_tlds_from_file()

        # general stop characters
        general_stop_chars = {'"', "<", ">", ";", "|"}
        # defining default stop chars left
        self._stop_chars_left = set(string.whitespace)
        self._stop_chars_left |= general_stop_chars | {"=", "]", ")", "}"}

        # default stop characters on left side from schema
        self._stop_chars_left_from_schema = self._stop_chars_left.copy() | {":"}

        # defining default stop chars left
        self._stop_chars_right = set(string.whitespace)
        self._stop_chars_right |= general_stop_chars

        # characters that are allowed to be right after TLD
        self._after_tld_chars = self._get_after_tld_chars()

    def _get_after_tld_chars(self) -> Set[str]:
        """Initialize after tld characters"""
        after_tld_chars = set(string.whitespace)
        after_tld_chars |= {"/", '"', "'", "<", ">", "?", ":", ".", ",", "|"}
        # get left enclosure characters
        _, right_enclosure = zip(*self._enclosure)
        # add right enclosure characters to be valid after TLD
        # for correct parsing of URL e.g. (example.com)
        after_tld_chars |= set(right_enclosure)

        return after_tld_chars

    def _reload_tlds_from_file(self):
        """
        Reloads TLDs from file and compile regexp.
        :raises: CacheFileError when cached file is not readable for user
        """

        tlds = sorted(self._load_cached_tlds(), key=len, reverse=True)
        tlds += self._ipv4_tld
        if self._extract_localhost:
            tlds.append("localhost")
        re_escaped = [re.escape(str(tld)) for tld in tlds]
        self._tlds_re = re.compile("|".join(re_escaped), flags=re.IGNORECASE)

    @property
    def extract_email(self) -> bool:
        """
        If set to True email will be extracted from text

        :rtype: bool
        """
        return self._extract_email

    @extract_email.setter
    def extract_email(self, extract: bool):
        """
        Set if emails will be extracted from text

        :param bool extract: True if emails should be extracted False otherwise
        """
        self._extract_email = extract

    @property
    def allow_mixed_case_hostname(self) -> bool:
        """
        If set to True host should contain mixed case letters (upper-case and lower-case)

        :rtype: bool
        """
        return self._allow_mixed_case_hostname

    @allow_mixed_case_hostname.setter
    def allow_mixed_case_hostname(self, allow_mixed_case: bool):
        """
        Set if mixed case hostnames are allowed

        :param bool allow_mixed_case: True if we should allow mixed case hostnames False otherwise
        """
        self._allow_mixed_case_hostname = allow_mixed_case

    @property
    def extract_localhost(self) -> bool:
        """
        If set to True 'localhost' will be extracted as URL from text

        :rtype: bool
        """
        return self._extract_localhost

    @extract_localhost.setter
    def extract_localhost(self, enable: bool):
        """
        Set if 'localhost' will be extracted as URL from text

        :param bool enable: True if 'localhost' should be extracted
            False otherwise
        """
        self._extract_localhost = enable

    @property
    def ignore_list(self) -> Set[str]:
        """
        Set of URLs to be ignored (not returned) while extracting from text

        :return: Returns set of ignored URLs
        :rtype: set(str)
        """
        return self._ignore_list

    @ignore_list.setter
    def ignore_list(self, ignore_list: Set[str]):
        """
        Set of URLs to be ignored (not returned) while extracting from text

        :param set(str) ignore_list: set of URLs
        """
        self._ignore_list = ignore_list

    def load_ignore_list(self, file_name):
        """
        Load URLs from file into ignore list

        :param str file_name: path to file containing URLs
        """
        with open(file_name) as f:
            for line in f:
                url = line.strip()
                if not url:
                    continue
                self._ignore_list.add(url)

    @property
    def permit_list(self):
        """
        Set of URLs that can be processed

        :return: Returns set of URLs that can be processed
        :rtype: set(str)
        """
        return self._permit_list

    @permit_list.setter
    def permit_list(self, permit_list):
        """
        Set of URLs that can be processed

        :param set(str) permit_list: set of URLs
        """
        self._permit_list = permit_list

    def load_permit_list(self, file_name):
        """
        Load URLs from file into permit list

        :param str file_name: path to file containing URLs
        """
        with open(file_name) as f:
            for line in f:
                url = line.strip()
                if not url:
                    continue
                self._permit_list.add(url)

    def update(self):
        """
        Update TLD list cache file.

        :return: True if update was successful False otherwise
        :rtype: bool
        """
        if not self._download_tlds_list():
            return False

        self._reload_tlds_from_file()

        return True

    def update_when_older(self, days: int) -> bool:
        """
        Update TLD list cache file if the list is older than
        number of days given in parameter `days` or if it does not exist.

        :param int days: number of days from last change
        :return: True if update was successful, False otherwise
        :rtype: bool
        """

        last_cache = self._get_last_cachefile_modification()
        if last_cache is None:
            return self.update()

        time_to_update = last_cache + timedelta(days=days)

        if datetime.now() >= time_to_update:
            return self.update()

        return True

    @staticmethod
    def get_version() -> str:
        """
        Returns version number.

        :return: version number
        :rtype: str
        """

        return __version__

    def get_after_tld_chars(self) -> List[str]:
        """
        Returns list of chars that are allowed after TLD

        :return: list of chars that are allowed after TLD
        :rtype: list
        """

        return list(self._after_tld_chars)

    def set_after_tld_chars(self, after_tld_chars: Iterable[str]):
        """
        Set chars that are allowed after TLD.

        :param list after_tld_chars: list of characters
        """

        self._after_tld_chars = set(after_tld_chars)

    def get_stop_chars_left(self) -> Set[str]:
        """
        Returns set of stop chars for text on left from TLD.

        :return: set of stop chars
        :rtype: set
        """
        return self._stop_chars_left

    def set_stop_chars_left(self, stop_chars: Set[str]):
        """
        Set stop characters for text on left from TLD.
        Stop characters are used when determining end of URL.

        :param set stop_chars: set of characters
        :raises: TypeError
        """
        if not isinstance(stop_chars, set):
            raise TypeError(
                "stop_chars should be type set "
                "but {} was given".format(type(stop_chars))
            )

        self._stop_chars_left = stop_chars

    def get_stop_chars_left_from_scheme(self) -> Set[str]:
        """
        Returns set of stop chars for text on left from scheme.

        :return: set of stop chars
        :rtype: set
        """
        return self._stop_chars_left_from_schema

    def set_stop_chars_left_from_scheme(self, stop_chars: Set[str]):
        """
        Set stop characters for text on left from scheme.
        Stop characters are used when determining end of URL.

        :param set stop_chars: set of characters
        :raises: TypeError
        """
        if not isinstance(stop_chars, set):
            raise TypeError(
                "stop_chars should be type set "
                "but {} was given".format(type(stop_chars))
            )

        self._stop_chars_left_from_schema = stop_chars

    def get_stop_chars_right(self) -> Set[str]:
        """
        Returns set of stop chars for text on right from TLD.

        :return: set of stop chars
        :rtype: set
        """
        return self._stop_chars_right

    def set_stop_chars_right(self, stop_chars: Set[str]):
        """
        Set stop characters for text on right from TLD.
        Stop characters are used when determining end of URL.

        :param set stop_chars: set of characters
        :raises: TypeError
        """
        if not isinstance(stop_chars, set):
            raise TypeError(
                "stop_chars should be type set "
                "but {} was given".format(type(stop_chars))
            )

        self._stop_chars_right = stop_chars

    def get_enclosures(self) -> Set[Tuple[str, str]]:
        """
        Returns set of enclosure pairs that might be used to enclosure URL.
        For example brackets (example.com), [example.com], {example.com}

        :return: set of tuple of enclosure characters
        :rtype: set(tuple(str,str))
        """
        return self._enclosure

    def add_enclosure(self, left_char: str, right_char: str):
        """
        Add new enclosure pair of characters. That and should be removed
        when their presence is detected at beginning and end of found URL

        :param str left_char: left character of enclosure pair - e.g. "("
        :param str right_char: right character of enclosure pair - e.g. ")"
        """
        assert len(left_char) == 1, "Parameter left_char must be character not string"
        assert len(right_char) == 1, "Parameter right_char must be character not string"
        self._enclosure.add((left_char, right_char))

        self._after_tld_chars = self._get_after_tld_chars()

    def remove_enclosure(self, left_char: str, right_char: str):
        """
        Remove enclosure pair from set of enclosures.

        :param str left_char: left character of enclosure pair - e.g. "("
        :param str right_char: right character of enclosure pair - e.g. ")"
        """
        assert len(left_char) == 1, "Parameter left_char must be character not string"
        assert len(right_char) == 1, "Parameter right_char must be character not string"
        rm_enclosure = (left_char, right_char)
        if rm_enclosure in self._enclosure:
            self._enclosure.remove(rm_enclosure)

        self._after_tld_chars = self._get_after_tld_chars()

    def _complete_url(
        self, text: str, tld_pos: int, tld: str, check_dns=False, with_schema_only=False
    ) -> str:
        """
        Expand string in both sides to match whole URL.

        :param str text: text where we want to find URL
        :param int tld_pos: position of TLD
        :param str tld: matched TLD which should be in text
        :param bool check_dns: filter results to valid domains
        :param bool with_schema_only: get domains with schema only
            (e.g. https://janlipovsky.cz but not example.com)
        :return: returns URL
        :rtype: str
        """

        left_ok = True
        right_ok = True

        # hack to fix Markdown link match
        possible_markdown = False
        right_enclosure_pos = None

        max_len = len(text) - 1
        end_pos = tld_pos
        start_pos = tld_pos
        in_scheme = False
        while left_ok or right_ok:
            if left_ok:
                if start_pos <= 0:
                    left_ok = False
                else:
                    # For Markdown link is typical to have "](" these
                    # brackets next to each other without white space
                    if text[start_pos] == "(" and text[start_pos - 1] == "]":
                        possible_markdown = True
                    if (
                        in_scheme
                        and text[start_pos - 1] in self._stop_chars_left_from_schema
                    ):
                        left_ok = False
                    if (
                        left_ok
                        and text[start_pos - 1] not in self._stop_chars_left
                        # Allow only ASCII characters in authority and schema
                        and ord(text[start_pos - 1]) <= 127
                    ):
                        start_pos -= 1
                    else:
                        left_ok = False
            if right_ok:
                if end_pos >= max_len:
                    right_ok = False
                else:
                    if text[end_pos + 1] not in self._stop_chars_right:
                        # correcting Markdown matches
                        if right_enclosure_pos is None and text[end_pos + 1] == ")":
                            right_enclosure_pos = end_pos + 1
                        end_pos += 1
                    else:
                        right_ok = False

            if text[start_pos : start_pos + 3] == "://":
                in_scheme = True

        # correcting Markdown matches
        if possible_markdown and right_enclosure_pos is not None:
            end_pos = right_enclosure_pos

        complete_url = text[start_pos : end_pos + 1].lstrip("/")
        # remove last character from url
        # when it is allowed character right after TLD (e.g. dot, comma)
        temp_tlds = {tld + c for c in self._after_tld_chars}
        # get only dot+tld+one_char and compare
        extended_tld = complete_url[len(complete_url) - len(tld) - 1 :]
        if extended_tld in temp_tlds:
            # We do not want to change found URL
            if not extended_tld.endswith("/"):
                complete_url = complete_url[:-1]

        complete_url = self._split_markdown(complete_url, tld_pos - start_pos)
        complete_url = self._remove_enclosure_from_url(
            complete_url, tld_pos - start_pos, tld
        )

        # search for enclosures before URL ignoring space character " "
        # when URL contains right enclosure character (issue #77)
        enclosure_map = {
            left_char: right_char for left_char, right_char in self._enclosure
        }
        if any(
            enclosure in complete_url[tld_pos - start_pos :]
            for enclosure in enclosure_map.values()
        ):
            enclosure_space_char = True
            enclosure_found = False
            tmp_start_pos = start_pos
            while enclosure_space_char:
                if tmp_start_pos <= 0:
                    break
                if text[tmp_start_pos - 1] == " ":
                    tmp_start_pos -= 1
                elif text[tmp_start_pos - 1] in enclosure_map.keys():
                    tmp_start_pos -= 1
                    enclosure_found = True
                else:
                    enclosure_space_char = False

            if enclosure_found:
                pre_url = text[tmp_start_pos:start_pos]
                extended_complete_url = pre_url + complete_url
                complete_url = self._remove_enclosure_from_url(
                    extended_complete_url, tld_pos - tmp_start_pos, tld
                )
        # Remove right enclosure characters that close an enclosure opened
        # before the URL, even when other words sit between the opening
        # character and the URL, e.g. "(see example.com/path)".
        # Only unmatched right characters are removed, so balanced pairs
        # inside the URL itself are kept. The budget for each right
        # character is the number of opening characters before the URL
        # that are not already closed there; it is computed once and
        # spent as characters are stripped. Budgets are aggregated by
        # right character so custom enclosures sharing a right character
        # behave deterministically.
        # A phrase enclosure is often followed by sentence punctuation,
        # e.g. "(see example.com/path).". Peel such a suffix off first;
        # it is dropped only if an enclosure character is stripped.
        asymmetric_right_chars = {
            right_char
            for left_char, right_char in self._enclosure
            if left_char != right_char
        }
        punctuation_suffix = ""
        core_url = complete_url
        while core_url and core_url[-1] in ".,!?:;…":
            punctuation_suffix = core_url[-1] + punctuation_suffix
            core_url = core_url[:-1]
        if core_url and core_url[-1] in asymmetric_right_chars:
            strip_budgets = {}
            left_chars_by_right = {}
            for left_char, right_char in self._enclosure:
                if left_char == right_char:
                    continue
                unmatched_left = 0
                depth = 0
                for char in reversed(text[:start_pos]):
                    if char == "\n":
                        break
                    if char == right_char:
                        depth += 1
                    elif char == left_char:
                        if depth == 0:
                            unmatched_left += 1
                        else:
                            depth -= 1
                strip_budgets[right_char] = (
                    strip_budgets.get(right_char, 0) + unmatched_left
                )
                left_chars_by_right.setdefault(right_char, []).append(
                    left_char
                )
            # Walk the trailing run of right enclosure characters from
            # the innermost outwards, spending each right character's
            # budget. This unwraps mixed nesting such as
            # "([see url])" in any order and keeps surplus characters
            # such as the last ")" in "(see url))".
            run_start = len(core_url)
            while run_start > 0 and core_url[run_start - 1] in strip_budgets:
                run_start -= 1
            candidate = core_url
            kept_chars = []
            stripped_any = False
            for right_char in core_url[run_start:]:
                excess = candidate.count(right_char) - sum(
                    candidate.count(left_char)
                    for left_char in left_chars_by_right[right_char]
                )
                if strip_budgets[right_char] > 0 and excess > 0:
                    strip_budgets[right_char] -= 1
                    stripped_any = True
                    # Remove this occurrence from the candidate so the
                    # excess count shrinks for the next character.
                    pos = candidate.rfind(right_char)
                    candidate = candidate[:pos] + candidate[pos + 1:]
                else:
                    kept_chars.append(right_char)
            complete_url = core_url[:run_start] + "".join(kept_chars)
            if not stripped_any:
                complete_url += punctuation_suffix

        # URL should not start/end with whitespace
        complete_url = complete_url.strip()
        # URL should not start with two backslashes
        if complete_url.startswith("//"):
            complete_url = complete_url[2:]
        # URL should not start with unreserved characters
        if complete_url.startswith(("-", ".", "~", "_")):
            complete_url = complete_url[1:]
        if not self._is_domain_valid(
            complete_url, tld, check_dns=check_dns, with_schema_only=with_schema_only
        ):
            return ""

        return complete_url

    def _validate_tld_match(self, text: str, matched_tld: str, tld_pos: int) -> bool:
        """
        Validate TLD match - tells if at found position is really TLD.

        :param str text: text where we want to find URLs
        :param str matched_tld: matched TLD
        :param int tld_pos: position of matched TLD
        :return: True if match is valid, False otherwise
        :rtype: bool
        """
        if tld_pos > len(text):
            return False

        right_tld_pos = tld_pos + len(matched_tld)
        if len(text) > right_tld_pos:
            if text[right_tld_pos] in self._after_tld_chars:
                if tld_pos > 0 and text[tld_pos - 1] not in self._stop_chars_left:
                    return True
        else:
            if tld_pos > 0 and text[tld_pos - 1] not in self._stop_chars_left:
                return True

        return False

    def _is_domain_valid(
        self, url: str, tld: str, check_dns=False, with_schema_only=False
    ):
        """
        Checks if given URL has valid domain name (ignores subdomains)

        :param str url: complete URL that we want to check
        :param str tld: TLD that should be found at the end of URL (hostname)
        :param bool check_dns: filter results to valid domains
        :param bool with_schema_only: URL must contain schema (protocol)
            to be considered valid
        :return: True if URL is valid, False otherwise
        :rtype: bool

        >>> extractor = URLExtract()
        >>> extractor._is_domain_valid("janlipovsky.cz", ".cz")
        True

        >>> extractor._is_domain_valid("https://janlipovsky.cz", ".cz")
        True

        >>> extractor._is_domain_valid("invalid.cz.", ".cz")
        False

        >>> extractor._is_domain_valid("invalid.cz,", ".cz")
        False

        >>> extractor._is_domain_valid("in.v_alid.cz", ".cz")
        False

        >>> extractor._is_domain_valid("-is.valid.cz", ".cz")
        True

        >>> extractor._is_domain_valid("not.valid-.cz", ".cz")
        False

        >>> extractor._is_domain_valid("http://blog/media/path.io.jpg", ".cz")
        False
        """

        if not url:
            return False

        scheme_pos = url.find("://")
        if scheme_pos == -1:
            if with_schema_only:
                return False
            url = "http://" + url
            added_schema = True
        else:
            added_schema = False

        url_parts = uritools.urisplit(url)
        # <scheme>://<authority>/<path>?<query>#<fragment>

        # authority can't start with @
        if url_parts.authority and url_parts.authority.startswith("@"):
            return False

        # if URI contains user info and schema was automatically added
        # the url is probably an email
        if url_parts.getuserinfo() and added_schema:
            # do not collect emails
            if not self._extract_email:
                return False
            else:
                # if we want to extract email we have to be sure that it
                # really is email -> given URL does not have other parts
                if (
                    url_parts.getport()
                    or url_parts.getpath()
                    or url_parts.getquery()
                    or url_parts.getfragment()
                ):
                    return False

        try:
            host = url_parts.gethost()
        except ValueError:
            self._logger.info(
                "Invalid host '%s'. " "If the host is valid report a bug.", url
            )
            return False

        if not host:
            return False

        if not self.allow_mixed_case_hostname:
            # we have to take url_parts.host instead of host variable because url_parts.host is not normalized
            if not (
                all(s.islower() for s in url_parts.host if s.isalpha())
                or all(s.isupper() for s in url_parts.host if s.isalpha())
            ):
                return False

        if self._permit_list and host not in self._permit_list:
            return False

        if host in self._ignore_list:
            return False

        # IP address are valid hosts
        is_ipv4 = isinstance(host, ipaddress.IPv4Address)
        if is_ipv4:
            return True

        # when TLD is a number the host must be IP
        if tld in self._ipv4_tld and not is_ipv4:
            return False

        host_parts = host.split(".")

        if self._extract_localhost and host_parts == ["localhost"]:
            return True

        if len(host_parts) <= 1:
            return False

        host_tld = "." + host_parts[-1]
        if host_tld.lower() != tld.lower():
            return False

        top = host_parts[-2]

        if self._hostname_re.match(top) is None:
            return False

        if check_dns:
            if self._cache_dns is True:
                dns_cache_install()
                self._cache_dns = False

            try:
                socket.gethostbyname(host)
            except socket.herror as err:
                if err.errno == 0:
                    self._logger.info(
                        "Unable to resolve address {}: {}".format(host, err)
                    )
                else:
                    self._logger.info(err)
                return False
            except Exception as err:
                self._logger.info(
                    "Unknown exception during gethostbyname({}) {!r}".format(host, err)
                )
                return False

        return True

    def _remove_enclosure_from_url(self, text_url: str, tld_pos: int, tld: str) -> str:
        """
        Removes enclosure characters from URL given in text_url.
        For example: (example.com) -> example.com

        :param str text_url: text with URL that we want to extract from
        enclosure of two characters
        :param int tld_pos: position of TLD in text_url
        :param str tld: matched TLD which should be in text
        :return: URL that has removed enclosure
        :rtype: str
        """

        enclosure_map = {
            left_char: right_char for left_char, right_char in self._enclosure
        }
        # get position of most right left_char of enclosure pairs
        left_pos = max(
            [
                text_url.rfind(left_char, 0, tld_pos)
                for left_char in enclosure_map.keys()
            ]
        )
        left_char = text_url[left_pos] if left_pos >= 0 else ""
        right_char = enclosure_map.get(left_char, "")
        # get count of left and right enclosure characters and
        left_char_count = text_url[: left_pos + 1].count(left_char)
        right_char_count = text_url[left_pos:].count(right_char)
        # we want to find only pairs and ignore rest (more occurrences)
        min_count = min(left_char_count, right_char_count)

        right_pos = len(text_url) + 1
        # find position of Nth occurrence of right enclosure character
        for i in range(max(min_count, 1)):
            right_pos = text_url[:right_pos].rfind(right_char)

        if right_pos < 0 or right_pos < tld_pos:
            right_pos = len(text_url)

        new_url = text_url[left_pos + 1 : right_pos]
        tld_pos -= left_pos + 1

        # Get valid domain when we have input as: example.com)/path
        # we assume that if there is enclosure character after TLD it is
        # the end URL itself therefore we remove the rest
        after_tld_pos = tld_pos + len(tld)
        if after_tld_pos < len(new_url):
            if new_url[after_tld_pos] in enclosure_map.values():
                new_url_tmp = new_url[:after_tld_pos]
                return self._remove_enclosure_from_url(new_url_tmp, tld_pos, tld)

        return new_url

    @staticmethod
    def _split_markdown(text_url: str, tld_pos: int) -> str:
        """
        Split markdown URL. There is an issue wen Markdown URL is found.
        Parsing of the URL does not stop on right place so wrongly found URL
        has to be split.

        :param str text_url: URL that we want to extract from enclosure
        :param int tld_pos: position of TLD
        :return: URL that has removed enclosure
        :rtype: str
        """
        # Markdown url can looks like:
        # [http://example.com/](http://example.com/status/210)

        left_bracket_pos = text_url.find("[")
        # subtract 3 because URL is never shorter than 3 characters
        if left_bracket_pos > tld_pos - 3:
            return text_url

        right_bracket_pos = text_url.find(")")
        if right_bracket_pos < tld_pos:
            return text_url

        middle_pos = text_url.rfind("](")
        if middle_pos > tld_pos:
            return text_url[left_bracket_pos + 1 : middle_pos]
        return text_url

    @staticmethod
    # TODO: fix DOC to accomodate to return value
    def _get_tld_pos(url: str, tld: str) -> int:
        """
        Return position of TLD in hostname.

        :param str url: URL in which TLD should be located
        :param str tld: TLD we want ot find
        :return:
        """
        tpm_url = "http://" + url if url.find("://") == -1 else url

        url_parts = uritools.urisplit(tpm_url)
        host = str(url_parts.gethost())
        # `host` is always returned in lowercase,
        # so make sure `url` & `tld` must also be lowercase,
        # otherwise the `find()` may fail.
        offset = url.lower().find(host)
        return host.rfind(tld.lower()) + offset

    # TODO: move type assertion to be Generator based
    # found https://stackoverflow.com/a/38423388/14669675
    def gen_urls(
        self, text: str, check_dns=False, get_indices=False, with_schema_only=False
    ) -> Generator[Union[str, Tuple[str, Tuple[int, int]]], None, None]:
        """
        Creates generator over found URLs in given text.

        :param str text: text where we want to find URLs
        :param bool check_dns: filter results to valid domains
        :param bool get_indices: whether to return beginning and
            ending indices as (<url>, (idx_begin, idx_end))
        :param bool with_schema_only: get domains with schema only
        :yields: URL or URL with indices found in text or empty string if nothing was found
        :rtype: str|tuple(str, tuple(int, int))
        """
        tld_pos = 0
        matched_tlds = self._tlds_re.findall(text)

        while matched_tlds:
            tld = matched_tlds.pop(0)
            tmp_text = text[tld_pos:]
            offset = tld_pos
            tld_pos = tmp_text.find(tld)
            validated = self._validate_tld_match(text, tld, offset + tld_pos)
            if tld_pos != -1 and validated:
                tmp_url = self._complete_url(
                    text,
                    offset + tld_pos,
                    tld,
                    check_dns=check_dns,
                    with_schema_only=with_schema_only,
                )

                if tmp_url:
                    # do not search for TLD in already extracted URL
                    tld_pos_url = self._get_tld_pos(tmp_url, tld)
                    # move cursor right after found TLD
                    tld_pos += len(tld) + offset
                    # move cursor after end of found URL
                    rest_url = tmp_url[tld_pos_url + len(tld) :]
                    tld_pos += len(rest_url)

                    # remove all matched TLDs that were found in currently
                    # extracted URL (tmp_url resp. rest_url)
                    while matched_tlds:
                        new_tld = matched_tlds[0]
                        tmp_tld_pos_url = rest_url.find(new_tld)
                        if tmp_tld_pos_url < 0:
                            break
                        rest_url = rest_url[tmp_tld_pos_url + len(new_tld) :]
                        matched_tlds.pop(0)

                    if get_indices:
                        yield tmp_url, (tld_pos - len(tmp_url), tld_pos)
                    else:
                        yield tmp_url

                    continue

            # move cursor right after found TLD
            tld_pos += len(tld) + offset

    def find_urls(
        self,
        text: str,
        only_unique=False,
        check_dns=False,
        get_indices=False,
        with_schema_only=False,
    ) -> List[Union[str, Tuple[str, Tuple[int, int]]]]:
        """
        Find all URLs in given text.

        :param str text: text where we want to find URLs
        :param bool only_unique: return only unique URLs
        :param bool check_dns: filter results to valid domains
        :return: list of URLs found in text
        :param bool get_indices: whether to return beginning and
            ending indices as (<url>, (idx_begin, idx_end))
        :param bool with_schema_only: get domains with schema only
            (e.g. https://janlipovsky.cz but not example.com)
        :rtype: list

        :raises URLExtractError: Raised when count of found URLs reaches
            given limit. Processed URLs are returned in `data` argument.
        """
        urls = self.gen_urls(
            text,
            check_dns=check_dns,
            get_indices=get_indices,
            with_schema_only=with_schema_only,
        )
        if self._limit is None:
            if only_unique:
                return list(OrderedDict.fromkeys(urls))
            return list(urls)

        result_urls: List[Union[str, Tuple[str, Tuple[int, int]]]] = []
        url = next(urls, "")
        url_count = 1
        while url:
            if url_count > self._limit:
                err = "Limit for extracting URLs was reached. [{} URLs]".format(
                    self._limit
                )
                self._logger.error(err)

                raise URLExtractError(err, data=result_urls)

            result_urls.append(url)
            url = next(urls, "")
            url_count += 1

        if only_unique:
            return list(OrderedDict.fromkeys(result_urls))
        return result_urls

    def has_urls(self, text: str, check_dns=False, with_schema_only=False) -> bool:
        """
        Checks if text contains any valid URL.
        Returns True if text contains at least one URL.

        :param text: text where we want to find URLs
        :param bool check_dns: filter results to valid domains
        :param bool with_schema_only: consider domains with schema only
        :return: True if et least one URL was found, False otherwise
        :rtype: bool
        """

        return any(
            self.gen_urls(text, check_dns=check_dns, with_schema_only=with_schema_only)
        )


class URLExtractError(Exception):
    """
    Raised when some error occurred during processing URLs.

    Attributes:
        message -- explanation of the error
        data -- input expression in which the error occurred
    """

    def __init__(self, message, data):
        self.data = data
        self.message = message


def report_issue(func):
    """Friendly message with link to GitHub for easier reporting"""

    @functools.wraps(func)
    def wrapper_urlextract_cli(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception:
            print(
                "Error: An unexpected error occurred. "
                "If you can't resolve this issue please report it to: "
                "https://github.com/lipoja/URLExtract/issues "
                "and help us improve urlextract!",
                file=sys.stderr,
            )
            raise

    return wrapper_urlextract_cli


@report_issue
def _urlextract_cli():
    """
    urlextract - command line program that will print all URLs to stdout
    Usage: urlextract [input_file] [-u] [-v]

    input_file - text file with URLs to extract
    """
    import argparse

    # TODO: add type checking here
    def get_args() -> Namespace:
        """Parse programs arguments"""
        parser = argparse.ArgumentParser(
            description="urlextract - prints out all URLs that were "
            "found in input file or stdin based on locating "
            "their TLDs"
        )

        ver = URLExtract.get_version()
        parser.add_argument(
            "-v",
            "--version",
            action="version",
            version="%(prog)s - version {}".format(ver),
        )

        parser.add_argument(
            "-u",
            "--unique",
            dest="unique",
            action="store_true",
            help="print out only unique URLs found in file",
        )

        parser.add_argument(
            "-dl",
            "--disable-localhost",
            dest="disable_localhost",
            action="store_true",
            help='disable extracting "localhost" as URL',
        )

        parser.add_argument(
            "-c",
            "--check-dns",
            dest="check_dns",
            action="store_true",
            help="print out only URLs for existing domain names",
        )

        parser.add_argument(
            "-i",
            "--ignore-file",
            metavar="<ignore_file>",
            type=str,
            default=None,
            help="input text file with URLs to exclude from extraction",
        )

        parser.add_argument(
            "-p",
            "--permit-file",
            metavar="<permit_file>",
            type=str,
            default=None,
            help="input text file with URLs that can be processed",
        )

        parser.add_argument(
            "-l",
            "--limit",
            dest="limit",
            type=int,
            default=DEFAULT_LIMIT,
            help="Maximum count of URLs that can be processed. "
            "Set 0 to disable the limit. "
            "Default: {}".format(DEFAULT_LIMIT),
        )

        parser.add_argument(
            "input_file",
            nargs="?",
            metavar="<input_file>",
            type=argparse.FileType(),
            default=sys.stdin,
            help="input text file with URLs to extract",
        )

        parsed_args = parser.parse_args()
        return parsed_args

    args = get_args()
    logging.basicConfig(
        level=logging.WARNING,
        stream=sys.stderr,
        format="%(asctime)s - %(levelname)s (%(name)s): %(message)s",
    )
    logger = logging.getLogger("urlextract")

    try:
        limit = None if args.limit <= 0 else args.limit
        urlextract = URLExtract(limit=limit)
        if args.disable_localhost:
            urlextract.extract_localhost = False
        if args.ignore_file:
            urlextract.load_ignore_list(args.ignore_file)
        if args.permit_file:
            urlextract.load_permit_list(args.permit_file)
        urlextract.update_when_older(30)
        content = args.input_file.read()
        try:
            for url in urlextract.find_urls(content, args.unique, args.check_dns):
                print(url)
        except URLExtractError as e:
            logger.error(
                "You can set limit using --limit parameter. "
                "See --help for more details."
            )
            for url in e.data:
                print(url)

    except CacheFileError as e:
        logger.error(str(e))
        sys.exit(-1)
    finally:
        args.input_file.close()


def dns_cache_install() -> None:
    try:
        from dns import resolver as dnspython_resolver_module  # type: ignore
        from dns_cache.resolver import ExceptionCachingResolver  # type: ignore

        if not dnspython_resolver_module.default_resolver:
            dnspython_resolver_module.default_resolver = ExceptionCachingResolver()
        del dnspython_resolver_module
    except ImportError:
        pass

    try:
        from dns.resolver import (  # type: ignore
            LRUCache,
            Resolver,
            _resolver,
            default_resolver,
            override_system_resolver,
        )
    except ImportError:
        return

    if default_resolver:
        if not default_resolver.cache:
            default_resolver.cache = LRUCache()
        resolver = default_resolver
    elif _resolver and _resolver.cache:
        resolver = _resolver
    else:
        resolver = Resolver()
        resolver.cache = LRUCache()
    override_system_resolver(resolver)


if __name__ == "__main__":
    _urlextract_cli()
