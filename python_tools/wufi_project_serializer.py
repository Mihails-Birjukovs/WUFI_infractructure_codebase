"""WUFI W6P serializer candidate: byte-planned edits and exclusive publication.
No solver execution, automatic physical parameterization or optimization admission.
"""
from pathlib import Path
from copy import copy
from dataclasses import dataclass
import shutil
from decimal import Decimal, InvalidOperation
import hashlib, os, tempfile, zipfile, xml.etree.ElementTree as ET

class ProjectValidationError(ValueError):
    """Invalid source, requested edit, or staged archive."""

def require(condition, message):
    if not condition:
        raise ProjectValidationError(message)

def sha256(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def _table():
    table = []
    for i in range(256):
        c = i << 24
        for _ in range(8):
            c = ((c << 1) ^ (0x04C11DB7 if c & 0x80000000 else 0)) & 0xFFFFFFFF
        table.append(c)
    return tuple(table)

_TABLE = _table()

def crc32_mpeg2(raw):
    c = 0xFFFFFFFF
    for b in raw:
        c = ((c << 8) & 0xFFFFFFFF) ^ _TABLE[((c >> 24) ^ b) & 255]
    return c

def canonical_checksum(raw, xml_member="wufi1d.xml"):
    require(isinstance(xml_member,str) and xml_member and not any(c in xml_member for c in ('/', chr(92), '=', '\r', '\n')), "Invalid checksum member name")
    return f"{xml_member}={crc32_mpeg2(raw):X}\n".encode("ascii")

def thickness(value):
    try:
        d = Decimal(str(value).strip().replace(',', '.'))
    except (InvalidOperation, TypeError, ValueError) as e:
        raise ProjectValidationError("Malformed layer thickness") from e
    require(d.is_finite() and d >= Decimal("0.001"), "Layer thickness must be finite and >= 0.001 m")
    return d

def validate_layer_thickness(layer):
    scalars = layer.findall("./Scalars/Scalar[@name='Thickness']")
    materials = layer.findall("./Material/Thickness")
    require(len(scalars) == len(materials) == 1, "Missing or ambiguous dual thickness fields")
    d=thickness(scalars[0].get("value"))
    require(d == thickness(materials[0].text), "Inconsistent layer/material thickness")
    return d

def parse_model(raw):
    try:
        root = ET.fromstring(raw, parser=ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True)))
    except ET.ParseError as e:
        raise ProjectValidationError("Malformed XML") from e
    cases = root.findall("./Cases/Case")
    require(bool(cases), "No WUFI cases")
    for case in cases:
        layers = case.findall("./Component/Layers/Layer")
        require(bool(layers), "Missing layers")
        for layer in layers:
            validate_layer_thickness(layer)
    return root

def tag_name(tag):
    if tag is ET.Comment: return '#comment'
    if tag is ET.ProcessingInstruction: return '#pi'
    return tag

def semantic_diff(old, new):
    """Exact tree-order diff. No insertion/deletion or tag changes allowed."""
    changes = []
    def walk(a, b, path):
        require(a.tag == b.tag and len(a) == len(b), f"Structural edit at {path}")
        for key in sorted(set(a.attrib) | set(b.attrib)):
            av, bv = a.get(key), b.get(key)
            if av != bv:
                changes.append((path, "@"+key, av, bv))
        for field in ("text", "tail"):
            av, bv = getattr(a,field), getattr(b,field)
            if av != bv:
                changes.append((path, field, av, bv))
        for i, (x, y) in enumerate(zip(a,b)):
            walk(x,y,f"{path}/{tag_name(x.tag)}[{i}]")
    a,b = parse_model(old), parse_model(new)
    walk(a,b,f"/{a.tag}")
    return tuple(changes)

def checked_members(z):
    names = z.namelist()
    require(len(names)==len(set(names)), "Duplicate ZIP entries")
    require(names.count("wufi1d.xml")==1 and names.count("~Checksum")==1, "Missing XML/checksum member")
    require(z.testzip() is None, "Damaged ZIP member")
    raw = z.read("wufi1d.xml")
    require(z.read("~Checksum")==canonical_checksum(raw), "Noncanonical or mismatched XML checksum")
    parse_model(raw)
    return names,raw

def member_sha(z,name):
    with z.open(name) as f:
        return hashlib.file_digest(f,"sha256").hexdigest()

@dataclass(frozen=True)
class ByteEdit:
    start: int
    expected: bytes
    replacement: bytes

def apply_byte_edits(raw, edits):
    """Apply an independently specified, ordered, non-overlapping byte plan."""
    out=[]; pos=0
    for edit in edits:
        require(isinstance(edit,ByteEdit) and type(edit.start) is int and isinstance(edit.expected,bytes) and isinstance(edit.replacement,bytes) and bool(edit.expected), "Invalid byte edit")
        end=edit.start+len(edit.expected)
        require(pos<=edit.start<end<=len(raw), "Overlapping, unordered or out-of-range byte edit")
        require(raw[edit.start:end]==edit.expected, "Expected byte token mismatch")
        out.extend((raw[pos:edit.start],edit.replacement));pos=end
    out.append(raw[pos:])
    return b''.join(out)

def publish_candidate(source, destination, expected_source_sha, edits, allowed_diff):
    """Stage in destination directory, validate, then publish exclusively via hard link.
    No overwrite fallback. Caller owns native lifecycle, input manifests and snapshots.
    Both the byte edit plan and allowed semantic changes must be independently specified before calling.
    """
    edits=tuple(edits);allowed_diff=tuple(allowed_diff)
    source,destination=Path(source),Path(destination)
    require(source.resolve()!=destination.resolve(), "Source/destination conflict")
    require(not destination.exists(), "Destination already exists")
    require(sha256(source)==expected_source_sha, "Source hash mismatch")
    fd, stage_name=tempfile.mkstemp(prefix=".wufi-stage-",suffix=".w6p",dir=destination.parent)
    os.close(fd)
    stage=Path(stage_name)
    try:
        with zipfile.ZipFile(source) as z:
            names,raw=checked_members(z)
            new_xml=apply_byte_edits(raw,edits)
            require(semantic_diff(raw,new_xml)==tuple(allowed_diff), "Unexpected semantic edits")
            with zipfile.ZipFile(stage,"w") as out:
                out.comment=z.comment
                for item in z.infolist():
                    meta=copy(item)
                    if item.filename=="wufi1d.xml":
                        out.writestr(meta,new_xml)
                    elif item.filename=="~Checksum":
                        out.writestr(meta,canonical_checksum(new_xml))
                    else:
                        with z.open(item) as src,out.open(meta,"w",force_zip64=item.file_size>=2**31) as dst:
                            shutil.copyfileobj(src,dst,1024*1024)
            with zipfile.ZipFile(stage) as out:
                other,actual=checked_members(out)
                require(other==names and actual==new_xml and out.comment==z.comment,"Staged readback mismatch")
                for name in names:
                    if name not in ("wufi1d.xml","~Checksum"):
                        require(member_sha(z,name)==member_sha(out,name),f"Unedited member changed: {name}")
        require(sha256(source)==expected_source_sha,"Source changed during staging")
        with stage.open("rb+") as f:
            os.fsync(f.fileno())
        expected=sha256(stage)
        # Hard-link publication is atomic and refuses an existing destination.
        # Unsupported filesystem -> explicit failure; no overwrite fallback.
        os.link(stage,destination)
        require(sha256(destination)==expected,"Published readback mismatch")
        return {"source_sha":expected_source_sha,"candidate_sha":expected,
                "xml_sha":hashlib.sha256(new_xml).hexdigest(),
                "checksum":canonical_checksum(new_xml).decode().strip(),
                "semantic_changes":len(allowed_diff),"byte_edits":len(edits)}
    finally:
        stage.unlink(missing_ok=True)
        # If publication succeeded but later verification failed, preserve the
        # destination as evidence; caller must quarantine rather than launch it.

def verify_input_manifest(expected):
    """Check caller-supplied digests; never create expected digests from unchecked inputs."""
    require(bool(expected), "Empty input manifest")
    for path, digest in expected.items():
        p=Path(path)
        require(p.is_file(), f"Input unavailable: {p.name}")
        require(sha256(p)==digest, f"Input digest mismatch: {p.name}")

def snapshot_inputs(expected, destination):
    """Exclusive private input copies; caller must explicitly map XML references.
    Failed partial snapshots are preserved for quarantine. No source mutation.
    """
    sources={Path(p):h for p,h in expected.items()}
    names=[p.name.casefold() for p in sources]
    require(len(names)==len(set(names)), "Input filename collision")
    verify_input_manifest(sources)
    d=Path(destination)
    d.mkdir(exist_ok=False)
    result={}
    for source,digest in sources.items():
        dest=d/source.name
        with source.open("rb") as src,dest.open("xb") as out:
            shutil.copyfileobj(src,out,1024*1024)
        require(sha256(dest)==digest, f"Snapshot digest mismatch: {dest.name}")
        result[str(dest)]=digest
    verify_input_manifest(sources)
    verify_input_manifest(result)
    return result
