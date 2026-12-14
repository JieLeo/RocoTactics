"""纯 Python RocoBinData 二进制配置解码器。

算法移植自同工作区 `rocom-parse/scripts/bin2json.py`（参照 CUE4Parse `FRocoBinData.cs`）：
- 识别文件头 magic `0x53DF17BE`
- 支持 `BinDataCompressed`（压缩表）、`BinData`（定长表）、`BinLocalize`（本地化串表）
- 自动结合 `BinConf/<表>.non` schema 与 `BinLocalize/dev_CN/<表>.bytes` 还原中文字段
- 零第三方依赖，仅使用 Python 标准库，兼容 PyInstaller 打包运行
"""
from __future__ import annotations

import json
import math
import struct
from pathlib import Path
from typing import Any

MAGIC = 0x53DF17BE
FOOTER_SIZES = {"BinDataCompressed": 68, "BinData": 56, "BinLocalize": 28}
ROW_SUFFIX = "_ROW"


class TruncatedBin(ValueError):
    """只有数据段、缺少表尾与常量表的残件。"""


class _Reader:
    __slots__ = ("data", "pos", "length")

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0
        self.length = len(data)

    def seek(self, pos: int) -> None:
        self.pos = pos

    def bytes(self, n: int) -> bytes:
        b = self.data[self.pos:self.pos + n]
        self.pos += n
        return b

    def _rd(self, fmt: str, size: int):
        v = struct.unpack_from(fmt, self.data, self.pos)[0]
        self.pos += size
        return v

    def u32(self) -> int:
        return self._rd("<I", 4)

    def i32(self) -> int:
        return self._rd("<i", 4)

    def u64(self) -> int:
        return self._rd("<Q", 8)

    def i64(self) -> int:
        return self._rd("<q", 8)

    def f32(self) -> float:
        return round(self._rd("<f", 4), 6)

    def byte(self) -> int:
        v = self.data[self.pos]
        self.pos += 1
        return v


def _read_table(r: _Reader, count: int) -> list[tuple[int, int, int]]:
    return [(r.u32(), r.i32(), r.i64()) for _ in range(count)]


class RocoBin:
    """解析单个 RocoBinData 二进制文件（表或本地化串表）。"""

    def __init__(self, data: bytes, schema: dict | None, bin_type: str, loc: "RocoBin | None" = None):
        r = _Reader(data)
        self.rows: dict[str, dict[str, Any]] = {}
        self.loc_strings: dict[int, str] = {}
        self._const: list[tuple[int, int, int]] = []
        self._r = r

        if r.length < 4 or r.u32() != MAGIC:
            raise ValueError(f"magic 不符: {data[:4].hex()}")

        footer_size = FOOTER_SIZES[bin_type]
        if r.length < footer_size + 4:
            raise TruncatedBin("文件长度不足表尾")

        r.seek(r.length - footer_size)
        f = self._footer(r, bin_type)
        if any(not 0 <= f[k] < r.length for k in (
            "data_section_offset", "data_table_offset",
            "constants_table_offset", "constants_section_offset",
        )):
            raise TruncatedBin("无表尾：文件只有数据段")

        if f["data_table_offset"] > 0:
            r.seek(f["data_table_offset"])
            data_table = _read_table(r, f["data_table_entries_count"])
        else:
            data_table = []
        if f["constants_table_offset"] > 0:
            r.seek(f["constants_table_offset"])
            self._const = _read_table(r, f["constants_table_entries_count"])

        if bin_type == "BinLocalize":
            for i in range(f["constants_table_entries_count"]):
                _, length, offset = self._const[i]
                if length == 0:
                    continue
                r.seek(offset)
                self.loc_strings[i + 1] = r.bytes(length).decode("utf-8", errors="replace")
            return

        if not data_table:
            return

        r.seek(f["data_section_offset"])
        key = (schema or {}).get("UniqueKey") or "id"
        for i in range(f["entries_count"]):
            _, length, offset = data_table[i]
            if length == 0:
                continue
            if offset != r.pos:
                r.seek(offset)
            row = self._struct(schema, loc)
            self.rows[str(row.get(key, f"Unknown_{i}"))] = row

    @staticmethod
    def _footer(r: _Reader, t: str) -> dict[str, int]:
        f = dict.fromkeys((
            "data_section_offset", "data_section_length", "entries_count", "struct_size",
            "data_table_offset", "data_table_entries_count", "constants_table_offset",
            "constants_table_entries_count", "constants_section_offset", "constants_section_length",
        ), 0)
        if t == "BinDataCompressed":
            f["data_section_offset"] = r.i64()
            f["data_section_length"] = r.i64()
            f["entries_count"] = r.i32()
            f["struct_size"] = r.i64()
            f["data_table_offset"] = r.i64()
            f["data_table_entries_count"] = r.i32()
            f["constants_table_offset"] = r.i64()
            f["constants_table_entries_count"] = r.i32()
            f["constants_section_offset"] = r.i64()
            f["constants_section_length"] = r.i64()
        elif t == "BinData":
            f["data_section_offset"] = r.i64()
            f["data_section_length"] = r.i64()
            f["entries_count"] = r.i32()
            f["struct_size"] = r.i64()
            f["constants_table_offset"] = r.i64()
            f["constants_table_entries_count"] = r.i32()
            f["constants_section_offset"] = r.i64()
            f["constants_section_length"] = r.i64()
        elif t == "BinLocalize":
            f["constants_table_offset"] = r.i64()
            f["constants_table_entries_count"] = r.i32()
            f["constants_section_offset"] = r.i64()
            f["constants_section_length"] = r.i64()
        return f

    def _string(self) -> str:
        r = self._r
        idx = r.u32()
        if idx == 0:
            return ""
        _, length, offset = self._const[idx - 1]
        saved = r.pos
        r.seek(offset)
        s = r.bytes(length).decode("utf-8", errors="replace")
        r.pos = saved
        return s

    def _array(self, prop: dict, loc: "RocoBin | None", is_dynamic: bool) -> list:
        r = self._r
        _, length, offset = self._const[r.i32() - 1]
        saved = r.pos
        r.seek(offset)
        elem_size = prop["Size"] if is_dynamic else 4
        out = [self._property(prop, loc) for _ in range(length // elem_size)]
        r.pos = saved
        return out

    def _property(self, prop: dict, loc: "RocoBin | None"):
        r = self._r
        t = prop["Type"]
        if t == "EUint32":
            return r.u32()
        if t == "EInt32":
            return r.i32()
        if t == "EInt64":
            return r.i64()
        if t == "EUint64":
            return r.u64()
        if t == "EFloat":
            return r.f32()
        if t == "EBool":
            return r.byte() != 0
        if t == "EString":
            return self._string()
        if t == "EStruct":
            return self._nested(prop["Struct"], loc)
        if t == "ELocalizedString":
            idx = r.i32()
            return loc.loc_strings.get(idx, "") if loc else idx
        raise ValueError(f"未知字段类型: {t}")

    def _struct(self, schema: dict, loc: "RocoBin | None") -> dict[str, Any]:
        r = self._r
        props = schema["Properties"]
        flags = r.bytes(math.ceil(len(props) / 8))
        row: dict[str, Any] = {}
        for j, prop in enumerate(props):
            if not (flags[j // 8] & (1 << (7 - (j % 8)))):
                continue
            dyn = prop.get("DynamicArray", False)
            if dyn or prop.get("ArrayDim") is not None:
                row[prop["Name"]] = self._array(prop, loc, dyn)
            else:
                row[prop["Name"]] = self._property(prop, loc)
        return row

    def _nested(self, schema: dict, loc: "RocoBin | None") -> dict[str, Any]:
        r = self._r
        _, _, offset = self._const[r.i32() - 1]
        saved = r.pos
        r.seek(offset)
        row = self._struct(schema, loc)
        r.pos = saved
        return row


def is_rocobin(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(4)
        return len(head) == 4 and struct.unpack("<I", head)[0] == MAGIC
    except OSError:
        return False


def locate_bin_root(root: Path | str) -> Path | None:
    """从解包根目录或 Bin 目录自身定位到包含 BinDataCompressed 的 Bin 根目录。"""
    p = Path(root)
    candidates = [
        p,
        p / "Bin",
        p / "ScriptC" / "Data" / "Bin",
        p / "NRC" / "Content" / "ScriptC" / "Data" / "Bin",
        p / "Content" / "ScriptC" / "Data" / "Bin",
    ]
    for cand in candidates:
        if (cand / "BinDataCompressed").is_dir():
            return cand
    if p.name == "BinDataCompressed" and p.is_dir():
        return p.parent
    return None


def locate_all_pb(root: Path | str) -> Path | None:
    """从解包根目录定位到 all.pb。"""
    p = Path(root)
    candidates = [
        p / "all.pb",
        p / "PB" / "all.pb",
        p / "ScriptC" / "Data" / "PB" / "all.pb",
        p / "NRC" / "Content" / "ScriptC" / "Data" / "PB" / "all.pb",
        p / "Content" / "ScriptC" / "Data" / "PB" / "all.pb",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def decode_bin_table(bin_root: Path | str, table_name: str, locale: str = "dev_CN") -> dict[str, dict[str, Any]] | None:
    """按表名加载已解码 JSON 或现场解码 `.bytes` + `.non` + 本地化串表。

    优先读取已存在且比 `.bytes` 新的 `.json`；否则直接内存解码 `.bytes` 返回 `RocoDataRows`。
    表不存在时返回 None。
    """
    broot = Path(bin_root)
    comp_dir = broot / "BinDataCompressed"
    name = table_name[:-5] if table_name.endswith(".json") else (
        table_name[:-6] if table_name.endswith(".bytes") else table_name
    )
    bytes_path = comp_dir / f"{name}.bytes"
    json_path = comp_dir / f"{name}.json"
    schema_path = broot / "BinConf" / f"{name}.non"
    loc_path = broot / "BinLocalize" / locale / f"{name}.bytes"

    # 若已有更新鲜的 .json（如 rocom-parse 预解码产物），直接读取
    if json_path.is_file():
        deps = [p for p in (bytes_path, schema_path, loc_path) if p.is_file()]
        if not deps or json_path.stat().st_mtime >= max(d.stat().st_mtime for d in deps):
            raw = json.loads(json_path.read_text(encoding="utf-8"))
            return raw.get("RocoDataRows", raw) if isinstance(raw, dict) else {}

    if not bytes_path.is_file():
        return None
    if not schema_path.is_file():
        raise FileNotFoundError(f"缺少表结构定义文件：{schema_path}")

    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    loc = None
    if loc_path.is_file() and is_rocobin(loc_path):
        loc = RocoBin(loc_path.read_bytes(), None, "BinLocalize")
    return RocoBin(bytes_path.read_bytes(), schema, "BinDataCompressed", loc).rows
