#!/usr/bin/env python3
"""
Consolidate William Stafford Archives EAD 2002 finding aids into a single file.

Strategy:
  - top-level.xml provides the complete collection-level metadata and the
    series/subseries scaffold (c01/c02 elements with did, scopecontent, arrangement).
  - Each subseries XML file contributes only its item-level DSC content (c01 elements
    in the subseries file), which become c03 elements in the merged file.
  - Series 11 has no subseries and no DSC; its c01 in the merged file is complete
    as-is from the top-level.
  - <extref> navigation links (pointing to the now-redundant separate finding aids)
    are stripped; plain text titles remain.
  - id attributes are added to every c01 (series) and c02 (subseries) to support
    future internal linking with <ref target="...">.
  - Template processing instructions (<?xm-replace_text ...?>) are stripped.
"""

import os
import re
import lxml.etree as ET

BASE = "/Users/jeremym/Sites/stafford-finding-aid-consolidation"
INPUT_DIR = os.path.join(BASE, "orig_xml")
OUTPUT_DIR = os.path.join(BASE, "merged_xml")
OUTPUT_FILE = os.path.join(OUTPUT_DIR, "stafford_merged.xml")
TOP_LEVEL_FILE = os.path.join(INPUT_DIR, "top-level.xml")

# series_5_subseries_4.xml has this eadid (same as top-level — data error in the original).
# Its DSC contains the full collection structure rather than AV item records, so we skip it.
TOP_LEVEL_ARK = '80444/xv83782'

DOCTYPE = (
    '<!DOCTYPE ead PUBLIC "+//ISBN 1-931666-00-8//DTD ead.dtd '
    '(Encoded Archival Description (EAD) Version 2002)//EN" "ead.dtd">'
)

# Phrases appended to subseries titles in extref text that should be removed.
# Uses \s+ between words to handle multi-line source text.
TITLE_CLEANUP_RE = re.compile(
    r'\s*\(view\s+detailed\s+finding\s+aid\)', re.IGNORECASE
)


# ---------------------------------------------------------------------------
# XML helpers
# ---------------------------------------------------------------------------

def make_parser():
    return ET.XMLParser(
        load_dtd=False,
        no_network=True,
        resolve_entities=False,
        recover=True,
    )


def parse_xml(filepath):
    return ET.parse(filepath, make_parser())


def is_component_tag(tag):
    """True if tag is a c0N element (c01, c02, ..., c12)."""
    return isinstance(tag, str) and bool(re.match(r'^c\d{2}$', tag))


# ---------------------------------------------------------------------------
# Build ARK → filepath index from all subseries XML files
# ---------------------------------------------------------------------------

def extract_ark(text):
    """Return normalised ARK string ('80444/xv29632') from any URL or identifier."""
    m = re.search(r'(?:ark:/)?(\d+/[a-zA-Z0-9]+)', text)
    return m.group(1) if m else None


def build_file_index(input_dir):
    """
    Return two indexes:
      ark_index  — ARK identifier → filepath
      pos_index  — (series_num, sub_num) → filepath  (filename-based fallback)

    The positional index handles cases where the eadid ARK in a subseries file
    doesn't match the ARK cited in the top-level extref (data inconsistencies in
    the originals).  Filename pattern: [sS]eries?_N_subseries_M.xml
    """
    ark_index = {}
    pos_index = {}
    pos_re = re.compile(r'\w+_(\d+)_subseries_(\d+)\.xml$', re.IGNORECASE)

    for fname in sorted(os.listdir(input_dir)):
        if fname == 'top-level.xml' or not fname.endswith('.xml'):
            continue
        filepath = os.path.join(input_dir, fname)

        # ARK index
        tree = parse_xml(filepath)
        eadid = tree.find('.//eadid')
        if eadid is not None:
            ark = extract_ark(eadid.get('identifier', ''))
            if ark:
                ark_index[ark] = filepath
                print(f"  indexed {ark}  ←  {fname}")

        # Positional index — exclude files that reuse the top-level ARK
        m = pos_re.match(fname)
        if m:
            file_ark = extract_ark(eadid.get('identifier', '')) if eadid is not None else None
            if file_ark == TOP_LEVEL_ARK:
                print(f"  SKIPPING positional index for {fname} "
                      f"(reuses top-level ARK — content is collection structure, not items)")
            else:
                key = (int(m.group(1)), int(m.group(2)))
                pos_index[key] = filepath

    return ark_index, pos_index


# ---------------------------------------------------------------------------
# Tree manipulation
# ---------------------------------------------------------------------------

def find_ark_in_extrefs(element):
    """Return the first ARK found in any <extref href=...> under element."""
    for extref in element.iter('extref'):
        ark = extract_ark(extref.get('href', ''))
        if ark:
            return ark
    return None


def strip_extrefs(element):
    """
    Replace every <extref> anywhere under element with its plain text content.
    Also removes template processing instructions (<?xm-replace_text ...?>).
    Text cleanup (removing navigation phrases) is applied.
    """
    # Remove processing instructions first (collect to avoid mutation-during-iter)
    for pi in list(element.iter(ET.ProcessingInstruction)):
        _splice_out(pi, replacement_text='')

    # Strip extref wrappers (collect first for same reason)
    for extref in list(element.iter('extref')):
        text = TITLE_CLEANUP_RE.sub('', ''.join(extref.itertext())).strip()
        _splice_out(extref, replacement_text=text)


def _splice_out(child, replacement_text):
    """
    Remove child element from its parent, folding replacement_text + child.tail
    into the preceding sibling's tail (or parent.text if child is first).
    """
    parent = child.getparent()
    if parent is None:
        return
    siblings = list(parent)
    idx = siblings.index(child)
    combined = replacement_text + (child.tail or '')
    if idx == 0:
        parent.text = (parent.text or '') + combined
    else:
        prev = siblings[idx - 1]
        prev.tail = (prev.tail or '') + combined
    parent.remove(child)


def rename_components(elem, offset):
    """
    Deep-copy elem, adding offset to the number in every c0N tag name.
    Processing instructions and comments are silently dropped.
    """
    tag = elem.tag
    if callable(tag):          # lxml uses callables for PI / Comment nodes
        return None

    m = re.match(r'^c(\d+)$', tag)
    new_tag = f'c{int(m.group(1)) + offset:02d}' if m else tag

    new_elem = ET.Element(new_tag, attrib=dict(elem.attrib))
    new_elem.text = elem.text
    new_elem.tail = elem.tail

    for child in elem:
        renamed = rename_components(child, offset)
        if renamed is not None:
            new_elem.append(renamed)

    return new_elem


def get_dsc_components(tree):
    """Return the c0N direct children of the <dsc> element (if any)."""
    dsc = tree.find('.//dsc')
    if dsc is None:
        return []
    return [ch for ch in dsc if is_component_tag(ch.tag)]


# ---------------------------------------------------------------------------
# Core DSC processing
# ---------------------------------------------------------------------------

def process_dsc(dsc_elem, ark_index, pos_index):
    used_paths = set()
    series_num = 0

    for c01 in dsc_elem.findall('c01'):
        series_num += 1
        series_id = f'series{series_num}'
        c01.set('id', series_id)

        c02_list = c01.findall('c02')

        if c02_list:
            # Normal case: series has subseries.
            # Strip extrefs from c01's own metadata (did, scopecontent, etc.)
            # but leave c02 children untouched for now.
            for child in c01:
                if child.tag != 'c02':
                    strip_extrefs(child)

            sub_num = 0
            for c02 in c02_list:
                sub_num += 1
                sub_id = f'series{series_num}sub{sub_num}'
                c02.set('id', sub_id)

                # Grab ARK before stripping the extref that contains it.
                ark = find_ark_in_extrefs(c02)
                strip_extrefs(c02)

                # Resolve filepath: ARK match first, filename-position fallback.
                filepath = None
                if ark and ark in ark_index:
                    filepath = ark_index[ark]
                elif (series_num, sub_num) in pos_index:
                    filepath = pos_index[(series_num, sub_num)]
                    if filepath not in used_paths:
                        print(f"  {sub_id}: ARK mismatch — using positional "
                              f"fallback {os.path.basename(filepath)}")

                if filepath and filepath not in used_paths:
                    used_paths.add(filepath)
                    subseries_tree = parse_xml(filepath)
                    items = get_dsc_components(subseries_tree)
                    if items:
                        print(f"  {sub_id}: merging {len(items):,} items "
                              f"from {os.path.basename(filepath)}")
                    else:
                        print(f"  {sub_id}: stub file (no DSC items) "
                              f"— {os.path.basename(filepath)}")
                    for item in items:
                        renamed = rename_components(item, 2)  # c01 → c03
                        if renamed is not None:
                            c02.append(renamed)

                elif filepath and filepath in used_paths:
                    print(f"  {sub_id}: file already merged — skipping")
                else:
                    print(f"  {sub_id}: no matching file found — skipping")

        else:
            # Series with no subseries in top-level (e.g., Series 11).
            strip_extrefs(c01)
            print(f"  {series_id}: no subseries, no DSC merge needed")


# ---------------------------------------------------------------------------
# Final cleanup: remove any remaining PIs and normalize whitespace
# ---------------------------------------------------------------------------

def remove_all_pis(tree):
    pis = tree.xpath('//processing-instruction()')
    for pi in pis:
        parent = pi.getparent()
        if parent is not None:
            _splice_out(pi, replacement_text='')


_WS_RE = re.compile(r'\s+')

def normalize_whitespace(tree):
    """
    Collapse runs of whitespace (including newlines/tabs) in all text nodes,
    then strip any residual navigation phrases that survived extref stripping.
    """
    for elem in tree.iter():
        if callable(elem.tag):
            continue
        if elem.text:
            text = _WS_RE.sub(' ', elem.text).strip()
            elem.text = TITLE_CLEANUP_RE.sub('', text).strip() or None
        if elem.tail:
            tail = _WS_RE.sub(' ', elem.tail).strip()
            elem.tail = TITLE_CLEANUP_RE.sub('', tail).strip() or None


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    print("=== Building file index ===")
    ark_index, pos_index = build_file_index(INPUT_DIR)
    print(f"Indexed {len(ark_index)} subseries files.\n")

    print("=== Parsing top-level.xml ===")
    top_tree = parse_xml(TOP_LEVEL_FILE)

    print("\n=== Processing DSC ===")
    dsc = top_tree.find('.//dsc')
    if dsc is None:
        raise RuntimeError("No <dsc> found in top-level.xml")
    process_dsc(dsc, ark_index, pos_index)

    print("\n=== Final cleanup ===")
    remove_all_pis(top_tree)
    print("Processing instructions removed.")
    normalize_whitespace(top_tree)
    print("Whitespace normalized.")

    print(f"\n=== Writing {OUTPUT_FILE} ===")
    top_tree.write(
        OUTPUT_FILE,
        pretty_print=True,
        xml_declaration=True,
        encoding='utf-8',
        doctype=DOCTYPE,
    )

    size_mb = os.path.getsize(OUTPUT_FILE) / (1024 * 1024)
    print(f"Done. Output: {size_mb:.1f} MB")


if __name__ == '__main__':
    main()
