"""Write or check the page that tells which machine of an installation each example name stands for.

  example_names.py write CONFIG [--config-dir DIR | --root DIR] [--out PATH]
  example_names.py check CONFIG [--config-dir DIR | --root DIR]

The core's documents name only an invented example lab (docs/example-lab.yaml).
A configuration lists, for each role of that lab, where the installation keeps
the real name and address, without repeating them. This script reads it and
writes one page: role, example name, real name, address, and the rule.

`check` fails when the page differs from what `write` would write, when a value
is not found where an entry says it is, or when an entry's example name is not
in the example lab. The script holds no name, address or path of any
installation: all of them come from the configuration.

Configuration (YAML, `format: 1`; later versions of this script keep reading
format 1, because the example lab's file is written once and never updated):

  format: 1
  example_lab: docs/example-lab.yaml   # the invented lab; omit in the example file itself
  page: notes/lab-names.md             # where `write` writes; omit to print
  title: Lab names                     # the page's title
  entries:
    - role: Hypervisor node 1
      example: node01
      rule: docs/specifications/technical-specification.md#some-heading   # optional
      name: <value>                                        # default: the example name
      address: <value>                                     # optional

`name` defaults to the example name, as in the example lab's own file. A <value> is one of:

  TEXT or {value: TEXT}                          the text itself
  {file: PATH, path: a.b.0.c}                    the value at that path in a YAML file; `@N` is
                                                 the N-th key of a mapping, or that key itself at the end
  {file: PATH, path: a.b, key_for: address}      the key of the mapping at that path whose
                                                 entry (or its `value` field) is this entry's address;
                                                 `exclude: REGEX` leaves out keys that match it
  {file: PATH, path: a.{name}.b}                 in an address: {name} is this entry's name
  ... and any of them with `pattern: REGEX`      the regular expression's first group of it

Where the files are (checkout_paths). CONFIG, a relative path, is in the tree its
path belongs to: metadata/config/... in the configuration (GRUMPYLAB_CONFIG_DIR,
or --config-dir), docs/... in the core. That tree is the list's home: its PATHs
and its page are relative to it. The example lab and the rule links are the
core's documents, checked in the core. When the home is another tree than the
core, the page links a rule at the core on GitHub (CORE_DOCS); in one tree, it
links it relative to the page. --root DIR names one tree holding both, as before
the split (tests).
Exit 0: done or matches. 1: the page differs. 2: the configuration is wrong
or a value is not found.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sys

import yaml

from checkout_paths import Tree, config_dir, inside, yaml_problem

ROOT = Path(__file__).resolve().parents[1]
# Where a configuration's page links the core's documents (the form of the configuration's own documents).
CORE_DOCS = "https://github.com/grumpyLab/grumpyLab-core/blob/main"
FORMATS = (1,)
COLUMNS = ("Role", "Example", "Name", "Address", "Rule")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Row:
    role: str
    example: str
    name: str
    address: str
    rule: str


def load_yaml(path: Path) -> object:
    try:
        return yaml.safe_load(path.read_text())
    except OSError as exc:
        raise ConfigError(f"{path}: {exc.__class__.__name__}: {exc}") from None
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path}: {yaml_problem(exc)}") from None


def named(root: Path, value: object, where: str, suffixes: tuple[str, ...] = (".yaml", ".yml")) -> Path:
    """The file under `root` that the list names; one outside it is refused."""
    try:
        return inside(root, value, suffixes)
    except ValueError as exc:
        raise ConfigError(f"{where}: {exc}") from None


def at(data: object, path: str, where: str) -> object:
    """The value at a dotted path: mapping keys, list indexes, and @N for a mapping's N-th key."""
    node = data
    parts = [p for p in str(path).split(".") if p] if path else []
    for index, part in enumerate(parts):
        if isinstance(node, dict) and part.startswith("@") and part[1:].isdigit() and int(part[1:]) < len(node):
            key = list(node)[int(part[1:])]
            if index == len(parts) - 1:
                return key  # the key itself: a name kept as a mapping key
            node = node[key]
        elif isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.lstrip("-").isdigit() and -len(node) <= int(part) < len(node):
            node = node[int(part)]
        else:
            raise ConfigError(f"{where}: {path!r} is not found (at {part!r})")
    return node


def anchors(text: str) -> set[str]:
    """The anchors of a Markdown page as GitHub makes them, and explicit <a id> ones."""
    found = set(re.findall(r'<a\s+(?:id|name)="([^"]+)"', text))
    seen: dict[str, int] = {}
    fence = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fence = not fence
        if fence or not (match := re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", line)):
            continue
        heading = re.sub(r"<[^>]+>", "", match.group(1))
        heading = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)
        slug = re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        found.add(slug if count == 0 else f"{slug}-{count}")
    return found


class Lab:
    """`root` holds the list's files; `core` the rule pages (the same folder before the split)."""

    def __init__(self, root: Path, core: Path | None = None):
        self.root = root
        self.core = root if core is None else core
        self._files: dict[str, object] = {}

    def file(self, name: str, where: str) -> object:
        if name not in self._files:
            path = named(self.root, name, where)
            if not path.is_file():
                raise ConfigError(f"{where}: {name} does not exist")
            self._files[name] = load_yaml(path)
        return self._files[name]

    def value(self, spec: object, where: str, address: str = "") -> str:
        if isinstance(spec, (str, int, float)) and not isinstance(spec, bool):
            spec = {"value": spec}
        if not isinstance(spec, dict):
            raise ConfigError(f"{where}: must be a mapping with value or file")
        unknown = set(spec) - {"value", "file", "path", "key_for", "exclude", "pattern"}
        if unknown:
            raise ConfigError(f"{where}: unknown {', '.join(sorted(unknown))}")
        if "value" in spec:
            if set(spec) - {"value", "pattern"}:
                raise ConfigError(f"{where}: value can't be combined with file")
            text = str(spec["value"])
        elif "file" in spec:
            node = at(self.file(str(spec["file"]), where), spec.get("path", ""), f"{where} in {spec['file']}")
            if "key_for" in spec:
                if spec["key_for"] != "address" or not address:
                    raise ConfigError(f"{where}: key_for needs the entry's address")
                if not isinstance(node, dict):
                    raise ConfigError(f"{where}: {spec.get('path')!r} in {spec['file']} is not a mapping")
                skip = re.compile(str(spec["exclude"])) if "exclude" in spec else None
                keys = [key for key, item in node.items()
                        if str(item.get("value") if isinstance(item, dict) else item) == address
                        and not (skip and skip.search(str(key)))]
                if len(keys) != 1:
                    raise ConfigError(f"{where}: {len(keys)} keys in {spec['file']} have the address, not one")
                text = str(keys[0])
            else:
                if isinstance(node, (dict, list)) or node is None:
                    raise ConfigError(f"{where}: {spec.get('path')!r} in {spec['file']} is not a single value")
                text = str(node)
        else:
            raise ConfigError(f"{where}: needs value or file")
        if "pattern" in spec:
            match = re.search(str(spec["pattern"]), text)
            if not match or not match.groups():
                raise ConfigError(f"{where}: the pattern doesn't match")
            text = match.group(1)
        if not text or "|" in text or "\n" in text:
            raise ConfigError(f"{where}: an empty value, or one with | or a line break")
        return text

    def rule(self, link: object, where: str) -> str:
        if not link:
            return ""
        page, _, anchor = str(link).partition("#")
        path = named(self.core, page, where, (".md", ".yaml", ".yml"))
        if not path.is_file():
            raise ConfigError(f"{where}: rule {page} does not exist")
        if anchor and anchor not in anchors(path.read_text()):
            raise ConfigError(f"{where}: rule {page} has no heading #{anchor}")
        return str(link)


def read_config(path: Path) -> dict:
    data = load_yaml(path)
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: not a mapping")
    if data.get("format") not in FORMATS:
        raise ConfigError(f"{path}: format {data.get('format')!r} is not one this script reads ({FORMATS})")
    if not isinstance(data.get("entries"), list) or not data["entries"]:
        raise ConfigError(f"{path}: no entries")
    return data


def rows(config_path: Path, root: Path, core: Path | None = None) -> tuple[dict, list[Row]]:
    """The table of the list at `config_path`, whose files are in `root`; the core's documents in `core`."""
    core = root if core is None else core
    config = read_config(config_path)
    lab = Lab(root, core)
    examples: set[str] | None = None
    if config.get("example_lab"):
        example = read_config(named(core, config["example_lab"], f"{config_path.name}: example_lab"))
        examples = {str(entry.get("example")) for entry in example["entries"] if isinstance(entry, dict)}
    result, roles, names = [], set(), set()
    for index, entry in enumerate(config["entries"]):
        where = f"{config_path.name}: entries[{index}]"
        if not isinstance(entry, dict) or not entry.get("role") or not entry.get("example"):
            raise ConfigError(f"{where}: needs role and example")
        role, example = str(entry["role"]), str(entry["example"])
        where = f"{config_path.name}: {role}"
        if role in roles or example in names:
            raise ConfigError(f"{where}: role or example {example} listed twice")
        roles.add(role)
        names.add(example)
        if examples is not None and example not in examples:
            raise ConfigError(f"{where}: {example} is not in the example lab {config['example_lab']}")
        # The example lab's own file names each machine by its example name.
        name_spec = entry.get("name", example)
        address_spec = entry.get("address")
        if isinstance(name_spec, dict) and "key_for" in name_spec:
            address = lab.value(address_spec, f"{where}: address") if address_spec is not None else ""
            name = lab.value(name_spec, f"{where}: name", address)
        else:
            name = lab.value(name_spec, f"{where}: name")
            if isinstance(address_spec, dict) and "path" in address_spec:
                address_spec = dict(address_spec, path=str(address_spec["path"]).replace("{name}", name))
            address = lab.value(address_spec, f"{where}: address") if address_spec is not None else ""
        result.append(Row(role, example, name, address, lab.rule(entry.get("rule"), where)))
    return config, result


def page(config: dict, config_name: str, table: list[Row], base: str = "", docs: str = "") -> str:
    """The page's text. Rule links go to `docs` (the core's documents elsewhere) when given,
    otherwise relative to the folder `base` (from the root) that the page is in."""
    def cell(text: str) -> str:
        return f"`{text}`" if text else ""

    lines = [
        f"# {config.get('title') or 'Lab names'}",
        "",
        f"Generated by `scripts/example_names.py` from `{config_name}`. Don't edit it: change the "
        "configuration, then `make example-names`. `make check` fails while the two differ.",
        "",
        "The core's documents name an invented example lab. Each row says which machine or value "
        "of this installation an example name stands for.",
        "",
        "| " + " | ".join(COLUMNS) + " |",
        "|" + "---|" * len(COLUMNS),
    ]
    for row in table:
        file, _, anchor = row.rule.partition("#")
        target = (f"{docs}/{file}" if docs else os.path.relpath(file, base or ".")) if row.rule else ""
        link = target + ("#" + anchor if anchor else "")
        rule = f"[{row.rule.split('/')[-1]}]({link})" if row.rule else ""
        lines.append(f"| {row.role} | {cell(row.example)} | {cell(row.name)} | {cell(row.address)} | {rule} |")
    return "\n".join(lines) + "\n"


def render(config_path: Path, root: Path, core: Path | None = None) -> tuple[dict, str]:
    core = root if core is None else core
    config, table = rows(config_path, root, core)
    try:
        shown = config_path.resolve().relative_to(root.resolve())
    except ValueError:
        shown = config_path.name
    base = os.path.dirname(str(config.get("page") or ""))
    docs = "" if root.resolve() == core.resolve() else CORE_DOCS
    return config, page(config, str(shown), table, base, docs)


def home(config_path: Path, trees: Tree) -> Path:
    """The tree that holds the list: its files and page are relative to it."""
    resolved = config_path.resolve()
    for root in (trees.config, trees.core):
        if root.resolve() == resolved or root.resolve() in resolved.parents:
            return root
    raise ConfigError(f"{config_path} is in neither the configuration {trees.config} nor the core {trees.core}")


def main(argv: list[str], out=print, err=None) -> int:
    err = err or (lambda message: print(message, file=sys.stderr))
    parser = argparse.ArgumentParser(prog="example_names.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("write", "check"))
    parser.add_argument("config", type=Path)
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--config-dir", type=Path,
                       help="the configuration tree (default: GRUMPYLAB_CONFIG_DIR, or this checkout when unset)")
    where.add_argument("--root", type=Path, help="one folder holding both the core's files and the list's")
    parser.add_argument("--out", type=Path, help="write here instead of the configuration's page")
    args = parser.parse_args(argv)
    if args.root is not None:
        trees = Tree(args.root, args.root)
    else:
        trees = Tree(ROOT, args.config_dir if args.config_dir is not None else config_dir())
    config_path = trees / args.config
    try:
        root = home(config_path, trees)
        config, text = render(config_path, root, trees.core)
        target = args.out or (named(root, config["page"], f"{args.config}: page", (".md",)) if config.get("page") else None)
    except ConfigError as exc:
        err(f"example_names: {exc}")
        return 2
    if args.command == "write":
        if target is None:
            out(text.rstrip("\n"))
        else:
            target.write_text(text)
            out(f"Wrote {args.out or config['page']}.")
        return 0
    if target is None:
        out(f"{args.config}: every value is found.")
        return 0
    if not target.is_file() or target.read_text() != text:
        err(f"example_names: {target} doesn't match {args.config}; run make example-names")
        return 1
    out(f"{target} matches {args.config}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
