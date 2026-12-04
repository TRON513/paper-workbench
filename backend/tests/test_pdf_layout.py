from paper_workbench.ingest import extract_pages


def positioned_pdf(*page_streams: str) -> bytes:
    overlay_font_id = 4 + 2 * len(page_streams)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{' '.join(f'{4 + index * 2} 0 R' for index in range(len(page_streams)))}] "
        f"/Count {len(page_streams)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for stream in page_streams:
        content = stream.encode("ascii")
        content_id = len(objects) + 2
        objects.extend([
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R /F2 {overlay_font_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>".encode(),
            f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream",
        ])
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Oblique >>")
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, body in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    start = len(output)
    output.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return bytes(output)


def glyphs(text: str, x: float, y: int, font: str = "F1") -> str:
    return f"BT /{font} 10 Tf {x} {y} Td ({text}) Tj ET\n"


def test_extract_page_deduplicates_overlay_and_reads_prose_columns_in_order():
    left = [f"Vision token merging mechanism step {number}." for number in range(15)]
    right = [f"Text guided ranking and pruning step {number}." for number in range(15)]
    rows = ""
    for number, (left_text, right_text) in enumerate(zip(left, right, strict=True)):
        baseline = 711 - number * 12
        rows += glyphs(left_text, 50, baseline)
        rows += glyphs(right_text, 324, baseline)
        if number == 0:
            rows += glyphs(right_text, 324.2, baseline) * 4
            rows += glyphs(right_text, 324.2, baseline, font="F2")
    rows += glyphs("2", 303.4, 53)
    pages = extract_pages(positioned_pdf(glyphs("Paper Title", 48, 720), rows))

    assert pages == ["Paper Title", "\n".join([*left, *right, "2"])]


def test_extract_title_page_keeps_chart_labels_out_of_the_abstract():
    title = "A long paper heading that spans the width of two independent prose columns"
    left = [f"Abstract and introduction, prose line {number}." for number in range(18)]
    right = [f"Figure caption and body, prose line {number}." for number in range(12)]
    chart_labels = ["99% Accuracy", "Labels: 64 192 256"]
    rows = glyphs(title, 133, 678) + glyphs("Research Team and Affiliations", 233, 642)
    rows += "".join(glyphs(line, 50, 560 - number * 12) for number, line in enumerate(left))
    rows += "".join(glyphs(line, 324, 560 - number * 12) for number, line in enumerate(chart_labels))
    rows += "".join(glyphs(line, 324, 428 - number * 12) for number, line in enumerate(right))

    assert extract_pages(positioned_pdf(rows)) == [
        "\n".join([title, "Research Team and Affiliations", *left, *chart_labels, *right]),
    ]


def test_extract_page_keeps_ruled_full_width_table_rows_together():
    rows = "50 723 m 560 723 l S\n"
    expected = []
    for number in range(15):
        baseline = 711 - number * 12
        rows += glyphs(f"Model and benchmark configuration {number}", 50, baseline)
        rows += glyphs(f"Vanilla accuracy latency score {number}", 324, baseline)
        expected.append(f"Model and benchmark configuration {number} Vanilla accuracy latency score {number}")

    assert extract_pages(positioned_pdf(rows)) == ["\n".join(expected)]


def test_extract_page_keeps_unruled_full_width_table_rows_together():
    rows = ""
    expected = []
    for number in range(15):
        baseline = 711 - number * 12
        rows += glyphs(f"Model and benchmark configuration {number}", 50, baseline)
        rows += glyphs("99.1%", 300, baseline)
        rows += glyphs(f"Vanilla accuracy latency score {number}", 335, baseline)
        expected.append(f"Model and benchmark configuration {number} 99.1% Vanilla accuracy latency score {number}")

    assert extract_pages(positioned_pdf(rows)) == ["\n".join(expected)]
