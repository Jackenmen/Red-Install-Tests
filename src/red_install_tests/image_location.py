import base64
import functools
import random
import re
import time
from collections.abc import Callable, Hashable
from typing import (
    Any,
    Final,
    Literal,
    NotRequired,
    ReadOnly,
    assert_never,
    get_args as typing_get_args,
)
from urllib.parse import urljoin, urlsplit, urlunsplit

import jsonquerylang
import niquests
from lxml import etree
from typing_extensions import TypedDict

from . import http

DEFAULT_JAVA_VERSION: Final = 25
DEFAULT_IMAGE_FORMAT: Final = "qcow2"
_ATTEMPT_COUNT: Final = 3

_etree_ns: Final = etree.FunctionNamespace(None)


def _xpath_string(obj: Any) -> str:
    if isinstance(obj, str):
        return obj
    if isinstance(obj, list):
        if not obj:
            return ""
        return str(obj[0])
    return str(obj)


def _xpath_string_list(obj: Any) -> list[str]:
    if isinstance(obj, list):
        if not obj:
            return []
        return list(filter(None, map(str, obj)))
    if isinstance(obj, str):
        return [obj] if obj else []
    processed_obj = str(obj)
    return [processed_obj] if processed_obj else []


@_etree_ns("ends-with")
def _xpath_endswith(context, hay: Any, needle: Any) -> bool:
    del context
    hay = _xpath_string(hay)
    needle = _xpath_string(needle)
    return hay.endswith(needle)


_GNU_CHECKSUM_PATTERN: Final = re.compile(
    r"^(?P<checksum>[0-9a-f]+)(?: +|\t+)\*?(?P<filename>.+)$"
)
_BSD_CHECKSUM_PATTERN: Final = re.compile(
    r"^(?P<algorithm>[A-Za-z0-9\-]+) *\((?P<filename>.+)\) *= *(?P<checksum>[0-9a-f]+)$"
)

OsType = Literal["darwin", "linux", "windows"]
ArchType = Literal["x86_64", "aarch64"]
ChecksumStyle = Literal["bsd", "gnu"]
ChecksumType = Literal["sha256", "sha512"]
ImageFormatType = Literal["qcow2", "raw", "raw+xz"]
RaspberryPiModel = Literal["raspi3b", "raspi4b"]
MachineType = Literal[RaspberryPiModel, None]
BootModeType = Literal["bios", "uefi", "uefi-secure-boot"]

RASPBERRY_PI_MODELS: Final[tuple[str, ...]] = typing_get_args(RaspberryPiModel)


class _BaseImageLocation(TypedDict):
    download_type: ReadOnly[
        Literal["checksum-file", "direct-url", "html", "json-file", "tart-image", "xml"]
    ]
    name: str
    os: ReadOnly[NotRequired[OsType]]
    arch: ReadOnly[NotRequired[ArchType]]
    expected_java_version: NotRequired[int]


class _DiskImageLocation(_BaseImageLocation):
    url: str
    image_format: NotRequired[ImageFormatType]
    machine_type: ReadOnly[NotRequired[MachineType]]
    boot_mode: ReadOnly[NotRequired[BootModeType]]


class ChecksumFileImageLocation(_DiskImageLocation, closed=True):
    download_type: Literal["checksum-file"]
    checksum_style: NotRequired[ChecksumStyle]
    checksum_type: NotRequired[ChecksumType]
    filename_pattern: str


class DirectUrlImageLocation(_DiskImageLocation, closed=True):
    download_type: Literal["direct-url"]
    checksum: str


class _BaseXmlImageLocation(_DiskImageLocation):
    download_type: Literal["html", "xml"]
    url_xpath: str
    checksum_url: NotRequired[str]
    checksum_type: NotRequired[ChecksumType]


class _XmlImageLocationChecksumFile(_BaseXmlImageLocation, closed=True):
    checksum_file_url_xpath: str
    checksum_style: NotRequired[ChecksumStyle]


class _XmlImageLocationChecksumValue(_BaseXmlImageLocation, closed=True):
    checksum_xpath: str


XmlImageLocation = _XmlImageLocationChecksumFile | _XmlImageLocationChecksumValue


class JsonFileImageLocation(_DiskImageLocation, closed=True):
    download_type: Literal["json-file"]
    url_json_query: str
    checksum_type: NotRequired[ChecksumType]
    checksum_json_query: str


class TartImageLocation(_BaseImageLocation, closed=True):
    download_type: Literal["tart-image"]
    os: Literal["darwin"]
    arch: Literal["aarch64"]
    image: str


ImageLocation = (
    ChecksumFileImageLocation
    | DirectUrlImageLocation
    | XmlImageLocation
    | JsonFileImageLocation
    | TartImageLocation
)


SpecType = Literal["disk", "ssh", "tart"]


class _BaseImageSpec(TypedDict):
    spec_type: ReadOnly[SpecType]
    name: ReadOnly[str]
    os: ReadOnly[OsType]
    arch: ReadOnly[ArchType]
    expected_java_version: ReadOnly[int]


class _ClosedBaseImageSpec(_BaseImageSpec, closed=True):
    pass


class DiskImageSpec(_BaseImageSpec, closed=True):
    spec_type: Literal["disk"]
    url: ReadOnly[str]
    checksum: ReadOnly[str]
    content_length_hint: ReadOnly[int | None]
    image_format: ReadOnly[ImageFormatType]
    machine_type: ReadOnly[MachineType]
    boot_mode: ReadOnly[BootModeType]


class SSHImageSpec(_BaseImageSpec, closed=True):
    spec_type: Literal["ssh"]
    ssh_host: ReadOnly[str]
    ssh_port: ReadOnly[int]
    ssh_username: ReadOnly[str]
    ssh_private_key_file: ReadOnly[str]


class TartImageSpec(_BaseImageSpec, closed=True):
    spec_type: Literal["tart"]
    os: Literal["darwin"]
    arch: Literal["aarch64"]
    image: ReadOnly[str]


ImageSpec = DiskImageSpec | SSHImageSpec | TartImageSpec


def _get_default_boot_mode(machine_type: MachineType) -> BootModeType:
    if machine_type in RASPBERRY_PI_MODELS:
        return "bios"
    # Using EFI versions without Secure Boot by default
    # since Secure Boot works pretty poorly across the large number of OSes we test.
    return "uefi"


def _create_base_image_spec(
    spec_type: SpecType, location: _BaseImageLocation
) -> _ClosedBaseImageSpec:
    os_type = location.get("os", "linux")
    arch = location.get("arch", "x86_64" if os_type != "darwin" else "aarch64")
    return {
        "spec_type": spec_type,
        "name": location["name"],
        "os": os_type,
        "arch": arch,
        "expected_java_version": location.get("expected_java_version", DEFAULT_JAVA_VERSION),
    }


def _create_disk_image_spec(
    location: _DiskImageLocation, *, url: str, checksum: str, content_length_hint: int | None
) -> DiskImageSpec:
    machine_type = location.get("machine_type")
    return {
        **_create_base_image_spec("disk", location),
        "spec_type": "disk",
        "image_format": location.get("image_format", DEFAULT_IMAGE_FORMAT),
        "machine_type": machine_type,
        "boot_mode": location.get("boot_mode") or _get_default_boot_mode(machine_type),
        "url": url,
        "checksum": checksum,
        "content_length_hint": content_length_hint,
    }


def _get_sort_keys_from_pattern(
    pattern: re.Pattern[str],
) -> tuple[tuple[str, Callable[[str], Hashable], bool], ...]:
    sort_keys_map = {}
    for group_name in pattern.groupindex:
        if not group_name.startswith("sort_key_"):
            continue
        try:
            raw_sort_index, type_name, sort_direction = group_name[len("sort_key_") :].split(
                "_", 2
            )
        except ValueError:
            raise ValueError(
                f"sort key group name {group_name} does not follow the expected format:"
                " sort_key_<index>_(str|int)_(asc|desc)>)"
            ) from None
        sort_index = int(raw_sort_index)
        if sort_index < 0:
            raise ValueError(f"sort key group {group_name} contains a negative index")
        if sort_index in sort_keys_map:
            raise ValueError("multiple sort keys have the same index")
        converter: Callable[[str], Hashable]
        match type_name:
            case "int":
                converter = int
            case "str":
                converter = str
            case _:
                raise ValueError(f"unexpected value type in sort key group {group_name}")
        match sort_direction:
            case "asc":
                reverse = False
            case "desc":
                reverse = True
            case _:
                raise ValueError(f"unexpected sort direction in sort key group {group_name}")
        sort_keys_map[sort_index] = (group_name, converter, reverse)
    return tuple(value for key, value in sorted(sort_keys_map.items()))


def _extract_checksum(
    url: str, *, checksum_style: ChecksumStyle, filename_pattern: str
) -> tuple[str, str, str]:
    r = http.get(url)
    checksum_pattern = _GNU_CHECKSUM_PATTERN if checksum_style == "gnu" else _BSD_CHECKSUM_PATTERN
    filename_re = re.compile(filename_pattern)
    sort_keys = _get_sort_keys_from_pattern(filename_re)

    matched_files = {}
    checksum_count = 0
    if not r.text:
        raise RuntimeError(f"could not decode response from URL: {url}")
    for line in r.text.splitlines():
        line = line.strip()
        if not line:
            continue
        match = checksum_pattern.match(line)
        if not match:
            continue
        checksum_count += 1
        filename = match.group("filename")
        filename_match = filename_re.search(filename)
        if filename_match is not None:
            groups = tuple(converter(filename_match[key]) for key, converter, _ in sort_keys)
            if groups in matched_files:
                raise RuntimeError(
                    f"At least 2 files matched by the specified pattern ({filename_re!r})"
                    f" returned the same sort key groups in the file at URL: {url}\n"
                    "If you're expecting to match multiple files, make sure that the pattern"
                    " includes sort key groups (named groups in the following format:"
                    " sort_key_<index>_(str|int)_(asc|desc)>) that uniquely identify that file."
                )
            matched_files[groups] = (filename, match.group("checksum"))

    if not checksum_count:
        raise RuntimeError(
            f"could not find any {checksum_style.upper()}-style checksums"
            f" in the file found at URL: {url}"
        )
    if not matched_files:
        raise RuntimeError(
            f"could not find any files matching the specified pattern ({filename_re!r})"
            f" in the file at URL: {url}"
        )

    sorted_matched_files = [(groups, *values) for groups, values in matched_files.items()]
    for idx, (_, _, reverse) in reversed([*enumerate(sort_keys)]):
        sorted_matched_files.sort(key=lambda tup: tup[0][idx], reverse=reverse)

    _, filename, checksum = sorted_matched_files[0]
    parsed_url = urlsplit(r.url or url)
    base_path, _, _ = parsed_url.path.rpartition("/")
    url = urlunsplit(parsed_url._replace(path=f"{base_path}/{filename}"))

    return (url, filename, checksum)


def _normalize_checksum(checksum_type: ChecksumType, checksum: str) -> str:
    match checksum_type:
        case "sha256":
            expected_length = 64
        case "sha512":
            expected_length = 128
        case _ as unreachable:
            assert_never(unreachable)

    checksum_parts = checksum.split(":", 1)
    checksum = checksum_parts[-1]
    if len(checksum_parts) == 2 and checksum_parts[0] != checksum_type:
        raise ValueError(
            f"Found checksum declares itself as {checksum_parts[0]}"
            f" but {checksum_type} was expected"
        )

    if len(checksum) != expected_length:
        # assume a base64-encoded checksum
        missing_padding = len(checksum) % 4
        if missing_padding:
            checksum += "=" * (4 - missing_padding)
        return base64.b64decode(checksum).hex()
    return checksum


def _get_validated_download_url(url: str) -> tuple[str, int | None]:
    resp = http.head(url, allow_redirects=True)
    header_value = resp.headers.get("content-length")
    url = resp.url or url
    # Check if we can actually initiate a download and manage to get some data back.
    # We'll stop once we manage to get 2 chunks of the response data.
    with http.get(url, stream=True) as resp:
        for idx, _ in enumerate(resp.iter_content(), 1):
            if idx == 2:
                break
    return url, int(header_value) if header_value else None


def _get_validated_download_url_from_many(
    resp_url: str, urls: list[str]
) -> tuple[str, int | None]:
    excs = []
    for url in urls:
        url = urljoin(resp_url, url)
        try:
            url, content_length_hint = _get_validated_download_url(url)
        except (niquests.exceptions.RetryError, niquests.ConnectionError, niquests.HTTPError) as e:
            excs.append(e)
        else:
            excs.clear()
            break
    else:
        raise ExceptionGroup("none of the download URLs could be validated", excs)
    return url, content_length_hint


class AutoRetryError(RuntimeError):
    """Image spec generation exceeded max download attempts."""


def _autoretry[T: ImageLocation, U: ImageSpec](func: Callable[[T], U]) -> Callable[[T], U]:
    @functools.wraps(func)
    def wrapper(location: T) -> U:
        # try a few times in case of failure to hopefully get a better mirror
        for attempt in range(1, _ATTEMPT_COUNT + 1):
            try:
                return func(location)
            except* (
                niquests.exceptions.RetryError,
                niquests.ConnectionError,
                niquests.HTTPError,
            ) as e:
                exc = e
                print(f"{location['name']}: Attempt {attempt} failed with error: {exc!r}")
                time.sleep(2**attempt + random.random())

        raise AutoRetryError(
            f"Exceeded max attempts while trying to generate image spec for {location['name']}"
        ) from exc

    return wrapper


@_autoretry
def _generate_image_spec_from_checksum_file(location: ChecksumFileImageLocation) -> DiskImageSpec:
    url = location["url"]
    checksum_type = location.get("checksum_type", "sha256")
    file_url, _, checksum = _extract_checksum(
        url,
        checksum_style=location.get("checksum_style", "gnu"),
        filename_pattern=location["filename_pattern"],
    )
    download_url, content_length_hint = _get_validated_download_url(file_url)

    return _create_disk_image_spec(
        location,
        url=download_url,
        checksum=f"{checksum_type}:{checksum}",
        content_length_hint=content_length_hint,
    )


def _generate_image_spec_from_direct_url(location: DirectUrlImageLocation) -> DiskImageSpec:
    download_url, content_length_hint = _get_validated_download_url(location["url"])
    return _create_disk_image_spec(
        location,
        url=download_url,
        checksum=location["checksum"],
        content_length_hint=content_length_hint,
    )


@_autoretry
def _generate_image_spec_from_json_file(location: JsonFileImageLocation) -> DiskImageSpec:
    url_json_query = jsonquerylang.compile(jsonquerylang.parse(location["url_json_query"]))
    url = location["url"]
    checksum_type = location.get("checksum_type", "sha256")

    r = http.get(url)
    try:
        data = r.json()
    except niquests.JSONDecodeError as exc:
        raise RuntimeError(f"could not decode response from URL: {url}") from exc

    query_result = url_json_query(data)
    if query_result is None:
        raise RuntimeError(
            "did not find an item matching provided URL JSON Query"
            f" ({location['url_json_query']!r}) in the JSON file at URL: {url}"
        )
    if isinstance(query_result, str):
        download_urls = [query_result]
    elif isinstance(query_result, list) and all(isinstance(v, str) for v in query_result):
        download_urls = query_result
    else:
        raise RuntimeError(
            f"provided URL JSON Query ({location['url_json_query']!r}) did not return"
            f" a string or a list of strings when evaluated on the JSON file at URL: {url}"
        )
    resp_url = r.url or url
    try:
        download_url, content_length_hint = _get_validated_download_url_from_many(
            resp_url, download_urls
        )
    except ExceptionGroup as e:
        raise ExceptionGroup(
            f"none of the download URLs matching provided URL JSON Query"
            f" ({location['url_json_query']!r}) in the JSON file at URL: {url} could be validated",
            e.exceptions,
        ) from None

    checksum = ""
    checksum_json_query = jsonquerylang.compile(
        jsonquerylang.parse(location["checksum_json_query"])
    )
    checksum = checksum_json_query(data)
    if checksum is None:
        raise RuntimeError(
            "did not find an item matching provided checksum JSON Query"
            f" ({location['checksum_json_query']!r}) in the JSON file at URL: {url}"
        )
    if not isinstance(checksum, str):
        raise RuntimeError(
            f"provided checksum JSON Query ({location['checksum_json_query']!r})"
            f" did not return a string when evaluated on the JSON file at URL: {url}"
        )
    checksum = _normalize_checksum(checksum_type, checksum)

    return _create_disk_image_spec(
        location,
        url=download_url,
        checksum=f"{checksum_type}:{checksum}",
        content_length_hint=content_length_hint,
    )


def _get_namespaces(root: etree._Element) -> dict[str, str]:
    namespaces = root.nsmap
    default_ns = namespaces.pop(None, None)
    if default_ns is not None:
        namespaces["_"] = default_ns
    return namespaces  # type: ignore[ty:invalid-explicit-return] # we popped `None` already


def _evaluate_xpath(root: etree._Element, xpath: str) -> Any:
    return root.xpath(xpath, namespaces=_get_namespaces(root))


@_autoretry
def _generate_image_spec_from_xml(location: XmlImageLocation) -> DiskImageSpec:
    url_xpath = location["url_xpath"]
    url = location["url"]
    checksum_url = location.get("checksum_url")
    checksum_type = location.get("checksum_type", "sha256")

    xml_cls = etree.HTML if location["download_type"] == "html" else etree.XML
    r = http.get(url)
    if not r.content:
        raise RuntimeError(f"could not decode response from URL: {url}")
    root = xml_cls(r.content)
    download_urls = _xpath_string_list(_evaluate_xpath(root, url_xpath))
    if not download_urls:
        raise RuntimeError(
            f"did not find any elements matching provided URL XPath ({url_xpath!r})"
            f" in the HTML file at URL: {url}"
        )
    resp_url = r.url or url
    try:
        download_url, content_length_hint = _get_validated_download_url_from_many(
            resp_url, download_urls
        )
    except ExceptionGroup as e:
        raise ExceptionGroup(
            f"none of the download URLs matching provided URL XPath ({url_xpath!r})"
            f" in the HTML file at URL: {url} could be validated",
            e.exceptions,
        ) from None

    checksum_root = root
    checksum_resp_url = resp_url
    if checksum_url:
        r = http.get(checksum_url)
        if not r.content:
            raise RuntimeError(f"could not decode response from URL: {checksum_url}")
        checksum_root = xml_cls(r.content)
        checksum_resp_url = r.url or checksum_url
    else:
        checksum_url = url

    checksum = ""
    if xpath := location.get("checksum_xpath"):
        checksums = _evaluate_xpath(checksum_root, xpath)
        if not checksums:
            raise RuntimeError(
                f"did not find any elements matching provided checksum XPath ({xpath!r})"
                f" in the HTML file at URL: {checksum_url}"
            )
        checksum = _normalize_checksum(checksum_type, checksums[0])
    if xpath := location.get("checksum_file_url_xpath"):
        checksum_file_url = _xpath_string(_evaluate_xpath(checksum_root, xpath))
        if not checksum_file_url:
            raise RuntimeError(
                f"did not find any elements matching provided checksum file URL XPath ({xpath!r})"
                f" in the HTML file at URL: {checksum_url}"
            )
        checksum_file_url = urljoin(checksum_resp_url, _xpath_string(checksum_file_url))

        parsed_download_url = urlsplit(download_url)
        _, _, download_filename = parsed_download_url.path.rpartition("/")

        _, _, checksum = _extract_checksum(
            checksum_file_url,
            checksum_style=location.get("checksum_style", "gnu"),
            filename_pattern=re.escape(download_filename),
        )

    if not checksum:
        raise RuntimeError("both checksum_xpath and checksum_file_url_xpath are missing")

    return _create_disk_image_spec(
        location,
        url=download_url,
        checksum=f"{checksum_type}:{checksum}",
        content_length_hint=content_length_hint,
    )


def _generate_image_spec_from_tart_image(location: TartImageLocation) -> TartImageSpec:
    return {
        **_create_base_image_spec("tart", location),
        "spec_type": "tart",
        "os": location["os"],
        "arch": location.get("arch", "aarch64"),
        "image": location["image"],
    }


def generate_image_spec(location: ImageLocation) -> ImageSpec:
    if location["download_type"] == "checksum-file":
        return _generate_image_spec_from_checksum_file(location)
    if location["download_type"] == "direct-url":
        return _generate_image_spec_from_direct_url(location)
    if location["download_type"] == "html":
        return _generate_image_spec_from_xml(location)
    if location["download_type"] == "json-file":
        return _generate_image_spec_from_json_file(location)
    if location["download_type"] == "tart-image":
        return _generate_image_spec_from_tart_image(location)
    if location["download_type"] == "xml":
        return _generate_image_spec_from_xml(location)
    raise ValueError("Unknown download type")
