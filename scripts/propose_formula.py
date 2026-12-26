"""Prepare a review bundle, or propose its exact bytes from a separate runner."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import prepare_formula as producer
from prepare_formula import decode, digest, require, sha

TAP = "b1ug/homebrew-tap"
ROOT = Path(__file__).resolve().parents[1]
FORMULA = "Formula/nb1.rb"
UPSTREAM = "https://github.com/" + producer.REPOSITORY
STABLE = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}"


def version_tuple(version):
    require(isinstance(version, str) and len(version) <= 128 and re.fullmatch(STABLE, version),
            "expected stable MAJOR.MINOR.PATCH")
    return tuple(map(int, version.split(".")))


def files(version):
    version_tuple(version)
    name = "releases/nb1-" + version
    return FORMULA, name + ".json", name + ".provenance.json"


def current_release(root):
    formula = (root / FORMULA).read_bytes()
    pattern = r'^  url "' + re.escape(UPSTREAM) + r'/archive/refs/tags/v(' + STABLE + r')\.tar\.gz"$'
    matches = re.findall(pattern, formula.decode(), re.MULTILINE)
    require(len(matches) == 1, "expected a single stable source URL in Formula/nb1.rb")
    version = matches[0]
    _, release, provenance = files(version)
    current = decode((root / release).read_bytes())
    record = decode((root / provenance).read_bytes())
    require(current["version"] == version and current == record["release_input"]
            and record["formula_sha256"] == digest(formula), "inconsistent tap records")
    renderer = record["upstream_files"][producer.RENDERER]["sha256"]
    require(re.fullmatch("[a-f0-9]{64}", renderer), "missing trusted renderer hash")
    template = record["upstream_files"][producer.TEMPLATE]["sha256"]
    require(re.fullmatch("[a-f0-9]{64}", template), "missing trusted template hash")
    return current, renderer, template


def latest(fetch):
    release = decode(fetch(producer.API + "/releases/latest", producer.MAX_METADATA))
    tag = release["tag_name"]
    require(isinstance(tag, str) and tag.startswith("v"), "expected a version tag")
    version_tuple(tag[1:])
    require(release["html_url"] == UPSTREAM + "/releases/tag/" + tag
            and release["draft"] is False and release["prerelease"] is False
            and release["published_at"] and type(release["id"]) is int and release["id"] > 0
            and sha(release["target_commitish"]), "expected a published stable release at an explicit commit")
    return tag[1:], release["id"], release["target_commitish"]


def check_tag(record, commit):
    chain = record["tag_objects"]
    require(2 <= len(chain) <= 9 and chain[-1] == {"type": "commit", "sha": commit}
            and all(obj["type"] == "tag" and sha(obj["sha"]) for obj in chain[:-1]),
            "expected an annotated tag pointing to the release commit")


def bundle_digest(data):
    return digest(json.dumps({name: digest(value) for name, value in data.items()}, sort_keys=True).encode())


def prepare(root, output, fetch=None):
    current, renderer, _ = current_release(root)
    target = latest(fetch or producer.PublicHTTP(None, None))
    version, release_id, commit = target
    if version_tuple(version) <= version_tuple(current["version"]):
        print("No newer stable release.")
        return None
    formula, release, provenance = files(version)
    require(not any((root / name).exists() for name in (release, provenance)), "release records already exist")
    tag = "v" + version
    url = UPSTREAM + "/archive/refs/tags/" + tag + ".tar.gz"
    fetch = fetch or producer.PublicHTTP(url, "https://codeload.github.com/b1ug/nb1/tar.gz/refs/tags/" + tag)
    archive = fetch(url, producer.MAX_ARCHIVE)
    value = {**current, "version": version, "source_url": url,
             "source_commit": commit, "source_sha256": digest(archive)}

    # Pin the executable renderer to the last reviewed version in the tap.
    # Reuse the producer's archive parser without changing its manual path.
    # The producer still checks every file and the live refs before execution.
    tree = {}

    def guarded_fetch(address, limit):
        if address == url:
            sources, _ = producer.verify_archive(archive, tree, commit)
            require(digest(sources[producer.RENDERER]) == renderer,
                    "upstream renderer changed, use manual preparation after review")
            return archive
        raw = fetch(address, limit)
        if address == producer.API + "/git/ref/tags/" + tag:
            require(decode(raw)["object"]["type"] == "tag", "expected an annotated tag")
        if address.startswith(producer.API + "/git/trees/"):
            tree.update({item["path"]: item for item in decode(raw)["tree"] if item["type"] == "blob"})
        return raw

    with tempfile.TemporaryDirectory() as tmp:
        review = Path(tmp) / "review"
        record = producer.prepare(value, review, guarded_fetch)
        check_tag(record, commit)
        require(record["release"]["id"] == release_id and record["release"]["prerelease"] is False
                and latest(fetch) == target, "release changed during preparation")
        data = {formula: (review / formula).read_bytes(), release: (json.dumps(value, indent=2) + "\n").encode(),
                provenance: (review / "provenance.json").read_bytes()}
    output.mkdir(mode=0o700)
    for name, content in data.items():
        (output / name).parent.mkdir(exist_ok=True)
        (output / name).write_bytes(content)
    print(f"Prepared {tag} from {commit}. Source SHA-256 {value['source_sha256']}.")
    return bundle_digest(data)


def github(path, **payload):
    """Use only fixed tap endpoints. Never pass an upstream URL to gh."""
    args = ["gh", "api", "--hostname", "github.com", "repos/" + TAP + "/" + path]
    if payload:
        args.extend(["--method", "POST", "--input", "-"])
    return decode(subprocess.check_output(args, input=json.dumps(payload).encode() if payload else None, timeout=45))


def changed_template(root, output):
    _, _, template = current_release(root)
    path, = (output / "releases").glob("*.provenance.json")
    candidate = decode(path.read_bytes())["upstream_files"][producer.TEMPLATE]["sha256"]
    require(re.fullmatch("[a-f0-9]{64}", candidate), "missing template digest")
    return candidate if candidate != template else ""


def check_bundle(root, folder, expected, fetch, reviewed_template):
    target = latest(fetch)
    version, release_id, commit = target
    current, renderer, template = current_release(root)
    require(version_tuple(version) > version_tuple(current["version"]), "not a newer version")
    formula, release, provenance = names = files(version)
    require(not any((root / path).exists() for path in (release, provenance)), "refusing to replace a release")
    require(folder.is_dir() and not folder.is_symlink(), "missing bundle")
    entries = list(folder.rglob("*"))
    require(all(not path.is_symlink() for path in entries) and
            {str(path.relative_to(folder)) for path in entries} == {*names, "Formula", "releases"},
            "unexpected review files")
    data = {}
    for name in names:
        path = folder / name
        require(path.is_file() and 0 < path.stat().st_size <= producer.MAX_INPUT, "invalid review file")
        data[name] = path.read_bytes()
    require(bundle_digest(data) == expected, "bundle changed")
    value, record = decode(data[release]), decode(data[provenance])
    url = UPSTREAM + "/archive/refs/tags/v" + version + ".tar.gz"
    require(value == {**current, "source_commit": commit, "version": version, "source_url": url,
                      "source_sha256": record["archive"]["sha256"]}
            and re.fullmatch("[0-9a-f]{64}", value["source_sha256"]) and value["fixture_only"] is False
            and record["release_input"] == value and record["release"]["id"] == release_id
            and record["release"]["prerelease"] is False and record["source_commit"] == commit
            and record["formula_sha256"] == digest(data[formula])
            and record["upstream_files"][producer.RENDERER]["sha256"] == renderer,
            "inconsistent review files")
    check_tag(record, commit)
    candidate = record["upstream_files"][producer.TEMPLATE]["sha256"]
    require(re.fullmatch("[a-f0-9]{64}", candidate) and candidate in {template, reviewed_template},
            "template changed, review the new template digest first")
    ref = decode(fetch(producer.API + "/git/ref/tags/v" + version, producer.MAX_METADATA))
    require(ref["ref"] == "refs/tags/v" + version and ref["object"]["sha"] == record["tag_objects"][0]["sha"]
            and ref["object"]["type"] == record["tag_objects"][0]["type"], "release tag moved")
    return target, data


def propose(root, folder, expected, base, api=github, fetch=None, reviewed_template=""):
    """Read review files as data. Never execute their contents or force a ref."""
    require(sha(base), "invalid base commit")
    fetch = fetch or producer.PublicHTTP(None, None)
    target, data = check_bundle(root, folder, expected, fetch, reviewed_template)
    version, _, source = target
    tag = "v" + version
    branch = "automation/nb1-" + tag
    if api("pulls?state=all&head=b1ug:" + branch + "&base=main"):
        print(f"An update PR for {tag} already exists or was closed.")
        return
    pending = api("pulls?state=open&base=main&per_page=100")
    require(len(pending) < 100, "cannot enumerate every open PR")
    for pr in pending:
        changed = api(f"pulls/{int(pr['number'])}/files?per_page=100")
        require(len(changed) < 100, "cannot enumerate all changes to an open PR")
        if any(FORMULA in (item["filename"], item.get("previous_filename")) for item in changed):
            print("Another Formula update is pending review.")
            return
    require(not api("git/matching-refs/heads/" + branch), "branch exists, inspect it manually")
    require(api("git/ref/heads/main")["object"]["sha"] == base, "main advanced")
    tree = api("git/commits/" + base)["tree"]["sha"]
    entries = [{"path": name, "type": "blob", "mode": "100644", "content": content.decode("utf-8")}
               for name, content in data.items()]
    require(sha(tree), "invalid base tree")
    new_tree = api("git/trees", base_tree=tree, tree=entries)["sha"]
    require(sha(new_tree), "invalid proposed tree")
    title = "Update nb1 to " + tag
    head = api("git/commits", tree=new_tree, parents=[base], message=title)["sha"]
    require(sha(head) and check_bundle(root, folder, expected, fetch, reviewed_template)[0] == target
            and api("git/ref/heads/main")["object"]["sha"] == base,
            "release or main changed")
    ref = api("git/refs", ref="refs/heads/" + branch, sha=head)
    require(ref["object"]["sha"] == head and ref["ref"] == "refs/heads/" + branch,
            "unexpected branch head")
    message = (f"Review [nb1 {tag}]({UPSTREAM}/releases/tag/{tag}) at `{source}`.\n\n"
               f"Source SHA-256 `{decode(data[files(version)[1]])['source_sha256']}`.\n\n"
               "Approve workflow runs if prompted. Verify native installation, update any version-specific "
               "documentation and obtain publication approval before merging.")
    if changed_template(root, folder):
        message += f"\n\nReview [the changed template]({UPSTREAM}/blob/{source}/{producer.TEMPLATE}) before allowing CI."
    try:
        result = api("pulls", head=branch, base="main", title=title, body=message)
    except (subprocess.SubprocessError, OSError, ValueError) as error:
        raise RuntimeError(f"Inspect {branch} and any existing PR before retrying.") from error
    require(result["head"]["sha"] == head and result["base"]["sha"] == base, "PR changed, inspect it manually")
    print("Created " + result["html_url"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "propose"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        checksum = prepare(ROOT, args.directory)
        if not checksum:
            return
        changed = changed_template(ROOT, args.directory)
        if changed:
            print(f"::warning::Template changed. Review it before a manual PR run. SHA-256 {changed}")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
                print("digest=" + checksum, file=out)
                print("changed_template=" + changed, file=out)
    else:
        require(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GH_TOKEN")
                and os.environ["GITHUB_REPOSITORY"] == TAP and os.environ["GITHUB_REF"] == "refs/heads/main"
                and os.environ["GITHUB_EVENT_NAME"] in {"workflow_dispatch", "schedule"}, "wrong workflow context")
        reviewed = ""
        if os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch":
            reviewed = os.environ.get("REVIEWED_TEMPLATE", "")
        propose(ROOT, args.directory, os.environ["EXPECTED_DIGEST"], os.environ["GITHUB_SHA"],
                reviewed_template=reviewed)


if __name__ == "__main__":
    main()
