#!/usr/bin/python
"""Make the shares that a Synology NAS lacks, with their NFS rules, and change nothing that is there but the rules of `follow`.

It calls DSM's own functions with DSM's program `synowebapi`, as root on the NAS. Synology describes them nowhere, but its own
published storage driver (github.com/SynologyOpenSource/synology-csi) uses the same: SYNO.Core.Share (list, create) and
SYNO.Core.FileServ.NFS.SharePrivilege (load, save). An answer in another form ends the run before a change.

    - name: Make the shares
      synology_shares:
        shares:
          - name: pods_01
            volume: /volume1
            quota_gb: 300        # only on Btrfs; without it there is none. Or no_quota: why the volume can't have one, refused on Btrfs
            checksums: false     # only on Btrfs; can't be changed later
            mode: "1777"         # of the top folder
            nfs:
              - {client: 192.0.2.0/29, access: rw, root_is: guest}   # root_is: guest, admin, or root for root's own rights
        only: [pods_01]          # these alone; empty: all of them
        follow: [pods_01]        # their NFS rules are kept as described, also when they have some

- Everything is looked at and compared before the first change. One thing that isn't as it has to be, and nothing is made.
- A share that is there is only compared. One that has no rule and is described with some gets them; that is also how a run
  goes on that broke off. DSM saves all rules of a share at once, so one that has a rule is never saved, unless `follow` names
  it: then rules are added, taken out and set right, but never all of them taken out.
- After every end that follows a first change it looks once more, also when a step failed, and says what became of the NFS server.
  What it saw before the first change stays in a file on the NAS until such a look has ended well, for a run that was killed.
- It deletes no share and no file of a share, and no rule but one of a share in `follow`.
- Python 3.9, the newest that Synology has a package for.
"""

import json
import os
import re
import subprocess
import time

from ansible.module_utils.basic import AnsibleModule

SHARE, RULES = "SYNO.Core.Share", "SYNO.Core.FileServ.NFS.SharePrivilege"
FLAVORS = (("sys", "sys"), ("kerberos", "krb5"), ("kerberos_integrity", "krb5i"), ("kerberos_privacy", "krb5p"))
# What root of a client becomes: DSM's word, and exports(5)'s.
SQUASH = {"root": "no_root_squash", "guest": "root_squash", "admin": "root_squash", "all_guest": "all_squash", "all_admin": "all_squash"}
ACCOUNTS = {"guest": "1025", "admin": "1024"}  # DSM's own, the same on every one
ERRORS = {"402": "there is no such share", "403": "it refuses a value", "3301": "there is one of that name", "3309": "it has as many shares as it can have",
          "3328": "it is busy with another change of a share; try again later", "2370": "it can't read the rules of that share"}
OWN = {"@eaDir", "#recycle", "#snapshot"}  # DSM's own folders in a share
KEYS = {"name", "volume", "description", "quota_gb", "no_quota", "checksums", "recycle_bin", "mode", "nfs"}
MB_IN_GB = 1024
BY_HAND = "Check by hand in DSM: the NFS rules of every other share, first of the one with the VMs' disks; that NFS is on; and that the VMs run"


class Refused(Exception):
    """Nothing was changed, or nothing more, and why."""


def share_errors(shares):
    """What is wrong with the description. make config-check asks the same (scripts/storage_config.py)."""
    if not isinstance(shares, list) or not all(isinstance(share, dict) for share in shares):
        return ["synology_shares is a list of shares"]
    errors, names = [], set()
    for share in shares:
        name = str(share.get("name"))
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", name) or name.lower() in ("true", "false", "null", "global", "homes", "home", "printers") or name.lower() in names:
            errors.append(f"share {name}: its name is there once, begins with a letter, and has at most 32 letters, digits, hyphens and underscores")
        names.add(name.lower())
        errors += [f"share {name}: unknown {key}" for key in sorted(set(share) - KEYS)]
        if not re.fullmatch(r"(/[\w.-]+)+", str(share.get("volume"))) or ".." in str(share.get("volume")):
            errors.append(f"share {name}: volume is the volume's folder, such as /volume1")
        if "quota_gb" in share and (type(share["quota_gb"]) is not int or share["quota_gb"] < 1):
            errors.append(f"share {name}: quota_gb is a whole number of GB")
        if "no_quota" in share and (not isinstance(share["no_quota"], str) or not share["no_quota"].strip() or "quota_gb" in share):
            errors.append(f"share {name}: no_quota is the reason why the volume can't have one, in place of quota_gb")
        errors += [f"share {name}: {key} is true or false" for key in ("checksums", "recycle_bin") if not isinstance(share.get(key, False), bool)]
        if not re.fullmatch(r"[01][0-7]{3}", str(share.get("mode"))) or not isinstance(share.get("mode"), str):
            errors.append(f"share {name}: mode is four digits in quotes, such as \"1777\"")
        rules = share.get("nfs", [])
        if not isinstance(rules, list) or not all(isinstance(rule, dict) for rule in rules):
            errors.append(f"share {name}: nfs is a list of rules")
            continue
        clients = [str(rule.get("client")) for rule in rules]
        for rule in rules:
            if not {"client", "access", "root_is"} <= set(rule) <= {"client", "access", "root_is", "confirms_early"} or not re.fullmatch(r"[A-Za-z0-9.:/-]+", str(rule["client"])):
                errors.append(f"share {name}: a rule has client (a name, an address or a network), access and root_is, and confirms_early if it has to be")
            elif rule["access"] not in ("rw", "ro") or rule["root_is"] not in ("guest", "admin", "root") or not isinstance(rule.get("confirms_early", False), bool):
                errors.append(f"share {name}, {rule['client']}: access is rw or ro, root_is is guest, admin or root, and confirms_early is true or false")
        if len(set(clients)) != len(clients):
            errors.append(f"share {name}: a client has two rules")
    return errors


def rule_for_dsm(rule):
    return {"client": rule["client"], "privilege": rule["access"], "root_squash": rule["root_is"], "async": rule.get("confirms_early", False), "crossmnt": False,
            "insecure": False, "security_flavor": {"kerberos": False, "kerberos_integrity": False, "kerberos_privacy": False, "sys": True}}


def meaning(rule):
    """What the export table has to say for a rule of DSM."""
    if rule["root_squash"] not in SQUASH or rule["privilege"] not in ("rw", "ro"):
        raise Refused(f"DSM has a rule for {rule['client']} in a form that isn't known here, so it can't be compared with the table in use")
    account = ACCOUNTS[rule["root_squash"].replace("all_", "")] if rule["root_squash"] != "root" else ""
    return (rule["privilege"], "async" if rule["async"] else "sync", SQUASH[rule["root_squash"]], account, bool(rule["insecure"]), bool(rule["crossmnt"]),
            ":".join(sorted(word for key, word in FLAVORS if rule["security_flavor"].get(key))))


def read_table(text):
    """{path: ({client: meaning}, the line itself)} of an export table as DSM writes it."""
    found = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        path, *clients = line.split()
        rules = {}
        for client in clients:
            match = re.fullmatch(r"([^\s()]+)\(([^()]*)\)", client)
            if not path.startswith("/") or not match:
                raise Refused("the export table has a line in a form that isn't known here")
            words = match[2].split(",")
            values = dict(word.split("=", 1) for word in words if "=" in word)
            squash = next((word for word in ("no_root_squash", "all_squash") if word in words), "root_squash")
            rules[match[1]] = ("rw" if "rw" in words else "ro", "async" if "async" in words else "sync", squash,
                               "" if squash == "no_root_squash" else values.get("anonuid", ""), "insecure" in words, "crossmnt" in words,
                               ":".join(sorted(values.get("sec", "sys").split(":"))))
        found[path.replace("\\040", " ")] = (rules, line)
    return found


def are_rules(found):
    needed = {"client", "privilege", "root_squash", "async", "insecure", "crossmnt", "security_flavor"}
    return isinstance(found, list) and all(isinstance(rule, dict) and needed <= set(rule) and isinstance(rule["security_flavor"], dict) for rule in found)


def whole(before):
    """Whether this is what snapshot() made. A file with anything else is no reason to believe that nothing was there."""
    return (isinstance(before, dict) and set(before) == {"shares", "rules", "lines", "touching", "nfs"}
            and all(isinstance(before[key], dict) for key in ("shares", "rules", "lines")) and bool(before["shares"]) and set(before["shares"]) == set(before["rules"])
            and all(isinstance(share, dict) for share in before["shares"].values()) and all(are_rules(rules) for rules in before["rules"].values())
            and all(isinstance(line, str) for line in before["lines"].values())
            and isinstance(before["touching"], list) and all(isinstance(name, str) for name in before["touching"])
            and (before["nfs"] is None or isinstance(before["nfs"], list) and [type(part) for part in before["nfs"]] == [str, int]))


class Nas:
    def __init__(self, webapi="/usr/syno/bin/synowebapi", exports="/etc/exports", mounts="/proc/mounts", version="/etc.defaults/VERSION", proc="/proc",
                 keep="/var/lib/grumpylab-storage/before.json", settle=20):
        self.webapi, self.exports, self.mounts, self.version_file, self.proc = webapi, exports, mounts, version, proc
        self.keep, self.settle = keep, settle  # for how many seconds the last look waits for what DSM still does

    def ask(self, api, method, **values):
        """DSM's answer. Its words about the call are on the error output, and only a code is passed on."""
        call = [self.webapi, "--exec", f"api={api}", f"method={method}", "version=1"]
        call += [f"{key}={value if isinstance(value, str) else json.dumps(value)}" for key, value in values.items()]
        run = subprocess.run(call, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, timeout=300, check=False)
        about = f"{method} of {values.get('name') or values.get('share_name') or 'all shares'}"
        try:
            answer = json.loads(run.stdout)
            if answer["success"] is True:
                data = answer.get("data") or {}
                if not isinstance(data, dict):
                    raise TypeError
                return data
            code = str(answer["error"]["code"])
        except (ValueError, KeyError, TypeError):
            raise Refused(f"DSM's answer to {about} has a form that isn't known here") from None
        raise Refused(f"DSM refuses {about}: {ERRORS.get(code, 'without a reason that is known here')} (error {code})")

    def version(self):
        with open(self.version_file) as file:
            return re.search(r'^productversion="?([0-9.]+)', file.read(), re.M)[1]

    def shares(self):
        found = self.ask(SHARE, "list", additional=["share_quota", "enable_share_cow", "recyclebin", "hidden"]).get("shares")
        if not isinstance(found, list) or not all(isinstance(share, dict) and isinstance(share.get("name"), str) and isinstance(share.get("vol_path"), str)
                                                  and isinstance(share.get("quota_value") or 0, (int, float)) for share in found):
            raise Refused("DSM's list of the shares has a form that isn't known here")
        return {share["name"]: share for share in found}

    def rules(self, name):
        found = self.ask(RULES, "load", share_name=name).get("rule")
        if not are_rules(found):
            raise Refused(f"DSM's rules of {name} have a form that isn't known here")
        return found

    def table(self):
        with open(self.exports) as file:
            return read_table(file.read())

    def volumes(self):
        """{folder: its file system}."""
        with open(self.mounts) as file:
            return {line.split()[1]: line.split()[2] for line in file if len(line.split()) > 2}

    # What was seen before the first change. It stays until a last look has ended well, so that a run that was killed leaves it.
    def kept(self):
        try:
            with open(self.keep) as file:
                before = json.load(file)
        except FileNotFoundError:
            return None
        except (ValueError, OSError):
            before = None
        if not whole(before):
            raise Refused(f"nothing was changed now. An earlier run broke off, and {self.keep}, where it kept what was there before, can't be read. {BY_HAND}. Then delete it")
        return before

    def kept_since(self):
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(os.stat(self.keep).st_mtime))

    def remember(self, before):
        os.makedirs(os.path.dirname(self.keep), mode=0o700, exist_ok=True)
        with open(f"{self.keep}.new", "w") as file:
            os.fchmod(file.fileno(), 0o600)
            json.dump(before, file)
            file.flush()
            os.fsync(file.fileno())
        os.rename(f"{self.keep}.new", self.keep)

    def forget(self):
        if os.path.exists(self.keep):
            os.unlink(self.keep)

    def nfs_started(self):
        """[which start of the machine this is, when the oldest thread of the NFS server started, in ticks after that]; None if there is
        no thread. No clock is asked: somebody may set it."""
        ticks = []
        with open(f"{self.proc}/sys/kernel/random/boot_id") as file:
            boot = file.read().strip()
        for number in os.listdir(self.proc):
            try:
                if number.isdigit():
                    with open(f"{self.proc}/{number}/stat") as file:
                        name, _, rest = file.read().partition("(")[2].rpartition(")")
                        if name == "nfsd":
                            ticks.append(int(rest.split()[19]))
            except OSError:
                continue  # it has ended meanwhile
        return [boot, min(ticks)] if ticks else None

    def look(self):
        """Everything as it is: the shares, each one's rules, and the table in use, which has to say the same."""
        shares, table = self.shares(), self.table()
        rules = {name: self.rules(name) for name in shares}
        differ, known = [], set()
        for name, share in shares.items():
            path = f"{share['vol_path']}/{name}"
            known.add(path)
            if {rule["client"]: meaning(rule) for rule in rules[name]} != table.get(path, ({}, ""))[0]:
                differ.append(f"the table in use says something else about {name} than DSM's own rules")
        differ += [f"the table in use has {path}, which no share of DSM is" for path in sorted(set(table) - known)]
        return shares, rules, table, differ


def empty(folder):
    return not [name for name in os.listdir(folder) if name not in OWN]


def mode_of(folder):
    return f"{os.stat(folder).st_mode & 0o7777:04o}"


def in_words(rule):
    return (f"{rule['client']} {'reads and writes' if rule['access'] == 'rw' else 'only reads'}, its root "
            f"{'keeps its rights' if rule['root_is'] == 'root' else 'is ' + rule['root_is']}{', and writes are confirmed early' if rule.get('confirms_early') else ''}")


def compare(share, there):
    """What differs in a share that is there. That is said, and never changed."""
    name, quota = share["name"], there.get("quota_value") or 0
    differ = []
    if there["vol_path"] != share["volume"]:
        differ.append(f"{name} is on {there['vol_path']}, and not on {share['volume']}")
    if quota != share.get("quota_gb", 0) * MB_IN_GB:
        differ.append(f"{name} has {f'a quota of {quota / MB_IN_GB:g} GB' if quota else 'no quota'}, and not {share['quota_gb']} GB" if "quota_gb" in share
                      else f"{name} has a quota of {quota / MB_IN_GB:g} GB, and is described without one")
    for key, field, words in (("checksums", "enable_share_cow", "checksums"), ("recycle_bin", "enable_recycle_bin", "a recycle bin")):
        if bool(there.get(field)) != share.get(key, False):
            differ.append(f"{name} is {'with' if there.get(field) else 'without'} {words}, and is described {'with' if share.get(key) else 'without'}")
    return differ


def differences(has, wanted):
    """What the rules of a share that follows a list become, one text for each client."""
    before, after = {rule["client"]: rule for rule in has}, {rule["client"]: rule for rule in wanted}
    return ([f"add {in_words(after[client])}" for client in sorted(set(after) - set(before))]
            + [f"take out {client}, which loses what it still has mounted there" for client in sorted(set(before) - set(after))]
            + [f"set {client} right, which has ({rule_in_words(before[client])}): {in_words(after[client])}" for client in sorted(set(before) & set(after))
               if meaning(before[client]) != meaning(rule_for_dsm(after[client]))])


def same_rules(one, other):
    return {rule["client"]: meaning(rule) for rule in one} == {rule["client"]: meaning(rule) for rule in other}


def plan(nas, wanted, seen):
    """(what is to be done, what stands against it). Asked for all shares before the first change."""
    shares, rules, _, against = seen
    volumes, todo, room, against = nas.volumes(), [], {}, list(against)
    for share in wanted:
        name, volume = share["name"], share["volume"]
        folder = f"{volume}/{name}"
        if "no_quota" in share and volumes.get(volume) == "btrfs":
            against.append(f"{name}: {volume} is btrfs and can have a quota, so give quota_gb in place of no_quota")
        there = shares.get(name) or next((found for other, found in shares.items() if other.lower() == name.lower()), None)
        if there:
            against += compare(share, there) if there["name"] == name else [f"there is a share {there['name']}, which DSM takes for the same name as {name}"]
            if against:
                continue
            if mode_of(folder) != share["mode"]:
                if empty(folder):
                    todo.append(("mode", share, f"give {folder}, which is empty, the mode {share['mode']}"))
                else:
                    against.append(f"{folder} has the mode {mode_of(folder)}, and not {share['mode']}, and isn't empty")
        else:
            if volume not in volumes:
                against.append(f"{name}: there is no volume {volume}")
                continue
            if volumes[volume] != "btrfs" and ("quota_gb" in share or share.get("checksums")):
                against.append(f"{name}: {volume} is {volumes[volume]}, and DSM has quotas and checksums only on Btrfs")
            if os.path.lexists(folder):
                against.append(f"{folder} is there, and is no share")
            space = os.statvfs(volume)
            free = room.setdefault(volume, space.f_bavail * space.f_frsize // 2**30)
            room[volume] = free - share.get("quota_gb", 0)
            if room[volume] < 0:
                against.append(f"{name}: {volume} has {free} GB free for it, which is less than its quota of {share['quota_gb']} GB")
            quota = f"a quota of {share['quota_gb']} GB" if "quota_gb" in share else "no quota"
            todo.append(("share", share, f"make the share {name} on {volume}, which has {free} GB free, with {quota}, {'' if share.get('checksums') else 'no '}checksums and "
                         f"{'a' if share.get('recycle_bin') else 'no'} recycle bin"))
            todo.append(("mode", share, f"give {folder} the mode {share['mode']}"))
        has = {rule["client"]: meaning(rule) for rule in rules.get(name, [])}
        described = {rule["client"]: meaning(rule_for_dsm(rule)) for rule in share.get("nfs", [])}
        if not has and described:
            todo.append(("rules", share, f"open {name} by NFS: {'; '.join(in_words(rule) for rule in share['nfs'])}"))
        elif has != described and share.get("follows") and described:
            todo.append(("follow", {**share, "had": rules[name]}, f"change who may use {name} by NFS: {'; '.join(differences(rules[name], share['nfs']))}"))
        elif has != described:
            against += [f"{name}: its rule for {client} isn't as described" for client in sorted(set(has) & set(described)) if has[client] != described[client]]
            against += [f"{name}: it has a rule for {client}, which isn't described" for client in sorted(set(has) - set(described))]
            against += [f"{name}: it has no rule for {client}. It has others, so nothing is added here" for client in sorted(set(described) - set(has))]
    return todo, against


def do(nas, what, share):
    """One step, and a look whether it is so. DSM can answer with success and change nothing."""
    name, folder = share["name"], f"{share['volume']}/{share['name']}"
    if what == "share":
        info = {"name": name, "vol_path": share["volume"], "desc": share.get("description", ""), "enable_share_cow": share.get("checksums", False),
                "enable_recycle_bin": share.get("recycle_bin", False), "recycle_bin_admin_only": True, "encryption": 0}
        if "quota_gb" in share:
            info["share_quota"] = share["quota_gb"] * MB_IN_GB
        nas.ask(SHARE, "create", name=name, shareinfo=info)
        there = nas.shares().get(name)
        if wrong := compare(share, there) if there else [f"{name} isn't there"]:
            raise Refused(f"DSM says that it made {name}, but {'; '.join(wrong)}. Look at it in DSM")
        if not os.path.isdir(folder):
            raise Refused(f"DSM says that it made {name}, but there is no {folder}")
    elif what == "mode":
        if not empty(folder):
            raise Refused(f"{folder} isn't empty any more, so its mode stays as it is")
        os.chmod(folder, int(share["mode"], 8))
        if mode_of(folder) != share["mode"]:
            raise Refused(f"{folder} has the mode {mode_of(folder)} after the change to {share['mode']}")
    else:
        wanted = [rule_for_dsm(rule) for rule in share["nfs"]]
        if not same_rules(nas.rules(name), share["had"] if what == "follow" else []):
            raise Refused(f"the rules of {name} have changed meanwhile, so nothing is saved over them")
        nas.ask(RULES, "save", share_name=name, rule=wanted)
        if not same_rules(nas.rules(name), wanted):
            raise Refused(f"DSM says that it saved the rules of {name}, but they aren't so. Run it again")


def run(nas, shares, only, versions, check, follow=()):
    """(changed, what was or would be done, what became of the NFS server)."""
    if errors := share_errors(shares):
        raise Refused("; ".join(errors))
    if unknown := sorted(set(only) - {share["name"] for share in shares}):
        raise Refused(f"no share {', '.join(unknown)} is described")
    shares = [{**share, "follows": share["name"] in follow} for share in shares]
    version = nas.version()
    if not any(version == known or version.startswith(f"{known}.") for known in versions):
        raise Refused(f"DSM is {version} here, and this was tried with {', '.join(versions)}. DSM's functions may have changed; try it with a preview first (synology_dsm_versions)")
    wanted = [share for share in shares if not only or share["name"] in only]
    kept, seen = nas.kept(), nas.look()
    earlier = ""
    if kept:
        now = nas.nfs_started()
        nfs = about_nfs(kept["nfs"], now, 0)
        problems = changes(kept, seen, shares) + ([nfs] if kept["nfs"] and not now else [])
        if problems:
            other = [share["name"] for share in shares if share["follows"] and any(problem.startswith(f"the rules of {share['name']} aren't as described") for problem in problems)]
            first = (f"If podman_hosts has changed since that run, go back to the list that it had, run this, and change the list after that: {', '.join(other)} may have the "
                     "rules of that list already. Otherwise: " if other else "")
            raise Refused(f"nothing was changed now. An earlier run of {nas.kept_since()} broke off, or its last look wasn't well. Otherwise than before it: "
                          f"{'; '.join(problems)}. {first}Put it right in DSM and run this again; {nas.keep}, which remembers it, then goes by itself. Only if somebody made "
                          f"the change on purpose, delete that file on the NAS" + ("" if nfs in problems else f". {nfs}"))
        earlier = f"An earlier run of {nas.kept_since()} broke off, and all other shares are as before it. {nfs}"
    todo, against = plan(nas, wanted, seen)
    if against:
        raise Refused("nothing was changed, because " + "; ".join(against) + (f". {earlier}" if earlier else ""))
    if check:
        said = [f"{earlier}. A run goes on from there."] if earlier else []
        if any(what in ("rules", "follow") for what, _, _ in todo):  # the first rules are saved by the same call
            said.append("DSM may restart its NFS server when it saves rules: Synology says nothing about it. Then every host with a share of this NAS waits "
                        "until it is back. A run says what happened")
        return bool(todo), [f"would {words}" for _, _, words in todo], " ".join(said)
    if not todo:
        return False, [], last_look(nas, kept, shares, [], [], "") if kept else ""
    before = kept or {**snapshot(seen), "nfs": nas.nfs_started()}
    before["touching"] = sorted(set(before["touching"]) | {share["name"] for _, share, _ in todo})
    nas.remember(before)
    number, failed = 0, ""
    for what, share, _ in todo:
        try:
            do(nas, what, share)
        except Exception as error:  # whatever it is, the last look comes, because something may have changed
            failed = str(error) if isinstance(error, (Refused, OSError, subprocess.TimeoutExpired)) else f"{type(error).__name__}: {error}"
            break
        number += 1
    return True, [f"did {words}" for _, _, words in todo], last_look(nas, before, shares, todo[:number], todo[number:], failed)


def snapshot(seen):
    """What a last look needs of the state before the first change. It holds names, settings and rules, and no secret."""
    shares, rules, table, _ = seen
    return {"shares": {name: settings(share) for name, share in shares.items()}, "rules": rules, "lines": {path: line for path, (_, line) in table.items()}, "touching": []}


def settings(share):
    return {key: share.get(key) for key in ("vol_path", "quota_value", "enable_share_cow", "enable_recycle_bin", "hidden")}


def rule_in_words(rule):
    """All that a rule of DSM says, so that two different ones never read the same."""
    root = {"root": "root keeps its rights", "guest": "root is guest", "admin": "root is admin"}.get(rule["root_squash"], f"root: {rule['root_squash']}")
    more = [words for key, words in (("async", "writes confirmed early"), ("insecure", "ports above 1024"), ("crossmnt", "file systems below it")) if rule[key]]
    flavors = "+".join(sorted(key for key, on in rule["security_flavor"].items() if on)) or "no security"
    return ", ".join([{"rw": "reads and writes", "ro": "only reads"}.get(rule["privilege"], str(rule["privilege"])), root, *more, flavors])


def rule_changes(was, now):
    """One text for each client whose rule is another one. In which order DSM lists them says nothing."""
    before, after = ({rule["client"]: rule_in_words(rule) for rule in rules} for rules in (was, now))
    return [f"{client} was ({before.get(client, 'not there')}) and is ({after.get(client, 'not there')})"
            for client in sorted(set(before) | set(after)) if before.get(client) != after.get(client)]


def changes(before, seen, described):
    """What is otherwise than before the first change, without what the run itself was to make."""
    shares, rules, table, against = seen
    against, named = list(against), set()
    for name, was in before["shares"].items():
        if name not in shares:
            against.append(f"{name} isn't there any more")
            continue
        now = settings(shares[name])
        if now != was:
            against.append(f"the settings of {name} have changed: {', '.join(f'{key} was {was.get(key)} and is {now[key]}' for key in now if now[key] != was.get(key))}")
        if name not in before["touching"] and (found := rule_changes(before["rules"][name], rules[name])):
            against.append(f"the rules of {name} have changed: {'; '.join(found)}")
            named.add(name)
    for path, line in before["lines"].items():
        name, now = path.rsplit("/", 1)[-1], table.get(path, ("", ""))[1]
        if name not in before["touching"] and name not in named and name in shares and sorted(now.split()) != sorted(line.split()):
            against.append(f"the line of {path} in the table in use has changed: it was ({' '.join(line.split()[1:])}) and is ({' '.join(now.split()[1:]) or 'not there'})")
    for share in described:
        if share["name"] in before["touching"] and rules.get(share["name"]):
            wanted = [rule_for_dsm(rule) for rule in share.get("nfs", [])]
            if same_rules(rules[share["name"]], before["rules"].get(share["name"], [])):
                continue  # not saved yet
            if not same_rules(rules[share["name"]], wanted):
                against.append(f"the rules of {share['name']} aren't as described: {'; '.join(rule_changes(wanted, rules[share['name']])).replace(' was (', ' is described as (')}")
    return against


def about_nfs(was, now, seconds):
    if now is None:
        return "No thread of the NFS server runs: NFS is off, and its clients have no storage" + ("" if was else ". It was off before, too")
    if was is None:
        return "The NFS server runs now, and didn't before"
    if was[0] != now[0]:
        return "The NAS itself was restarted since the first change"
    if was[1] != now[1]:
        return "DSM restarted its NFS server. The clients waited meanwhile: look at the VMs whose disks are there"
    return f"The NFS server was not restarted within {seconds} seconds" if seconds else "The NFS server was not restarted"


def last_look(nas, before, shares, done, undone, failed):
    """After every end that follows a first change. DSM may take a moment, so it looks until the time is over."""
    until, problems, unanswered = time.monotonic() + nas.settle, [], ""
    # What this run has finished is compared with its description once more.
    finished = [share for share in shares if share["name"] in {one["name"] for _, one, _ in done} - {one["name"] for _, one, _ in undone}]
    while True:
        last = time.monotonic() >= until
        try:
            seen, unanswered = nas.look(), ""
            problems = changes(before, seen, shares)
            if not problems:
                todo, against = plan(nas, finished, seen)
                problems = against + [f"it still had to {words}" for _, _, words in todo]
        except (Refused, OSError, subprocess.TimeoutExpired) as error:
            problems, unanswered = [], str(error)
        now = nas.nfs_started()
        nfs = about_nfs(before["nfs"], now, nas.settle)
        if last or not problems and not unanswered and now and now != before["nfs"]:  # a restart is seen, and all is well
            break
        time.sleep(min(2, max(0.05, until - time.monotonic())))
    off = bool(before["nfs"]) and not now  # it ran before, and that is no good end, whatever the shares say
    if not problems and not unanswered and not off:
        nas.forget()
        if not failed:
            return f"{nfs}."
    said = [failed or "it is made, but not all is well", f"Done: {'; '.join(f'did {words}' for _, _, words in done) or 'nothing'}"]
    if unanswered:
        made = [share["name"] for what, share, _ in done if what in ("rules", "follow")]
        said.append(f"The last look got no answer ({unanswered})" + (f". {', '.join(made)} is made and open to its clients" if made else "")
                    + f". {BY_HAND}")
    elif problems:
        said.append(f"The last look found: {'; '.join(problems)}. Put it right in DSM and run this again")
    elif off:
        said.append("The last look found all other shares as before, but NFS isn't. Turn it on in DSM, look at the VMs, and run this again")
    else:
        said.append("The last look found all other shares as before. Another run goes on from here")
    raise Refused(". ".join([*said, nfs]))


def main():
    module = AnsibleModule(supports_check_mode=True, argument_spec={
        "shares": {"type": "list", "elements": "dict", "required": True},
        "only": {"type": "list", "elements": "str", "default": []},
        "follow": {"type": "list", "elements": "str", "default": []},
        "versions": {"type": "list", "elements": "str", "required": True},
        # Where DSM has its own; the tests give others.
        "places": {"type": "dict", "default": {}},
    })
    try:
        changed, said, nfs = run(Nas(**module.params["places"]), module.params["shares"], module.params["only"], module.params["versions"], module.check_mode,
                                 module.params["follow"])
    except Refused as refused:
        module.fail_json(msg=str(refused))
    except OSError as error:
        module.fail_json(msg=f"{error.filename}: {error.strerror}")
    except subprocess.TimeoutExpired:
        module.fail_json(msg="DSM hasn't answered for five minutes")
    module.exit_json(changed=changed, said=said, nfs=nfs)


if __name__ == "__main__":
    main()
