import os
import io
import zipfile
import xml.etree.ElementTree as ET
import fitz  # PyMuPDF

def _extract_shapes_text(shapes) -> list[str]:
    """Recursively extract text from PowerPoint shapes, including text frames, tables, and groups."""
    chunks = []
    # Sort shapes roughly top-to-bottom, left-to-right when coordinates are available
    try:
        ordered_shapes = sorted(
            shapes,
            key=lambda s: (getattr(s, "top", 0) or 0, getattr(s, "left", 0) or 0)
        )
    except Exception:
        ordered_shapes = list(shapes)

    for shape in ordered_shapes:
        # Nested group shapes
        if hasattr(shape, "shapes"):
            chunks.extend(_extract_shapes_text(shape.shapes))

        # Standard text frame
        if getattr(shape, "has_text_frame", False):
            lines = [p.text.strip() for p in shape.text_frame.paragraphs if p.text and p.text.strip()]
            if lines:
                chunks.append("\n".join(lines))

        # Tables (common in PowerPoint CVs)
        if getattr(shape, "has_table", False):
            for row in shape.table.rows:
                seen_cells = set()
                row_cells = []
                for cell in row.cells:
                    # Avoid duplicating merged cells
                    cell_id = id(cell._tc) if hasattr(cell, "_tc") else id(cell)
                    if cell_id in seen_cells:
                        continue
                    seen_cells.add(cell_id)
                    cell_text = cell.text.strip()
                    if cell_text:
                        row_cells.append(cell_text)
                if row_cells:
                    chunks.append(" | ".join(row_cells))

    return chunks


def _extract_pptx_text(file_bytes: bytes, filename: str) -> str:
    """Extract plain text from a .pptx file using python-pptx with XML fallback."""
    try:
        from pptx import Presentation
        prs = Presentation(io.BytesIO(file_bytes))
        slide_texts = []
        for idx, slide in enumerate(prs.slides, start=1):
            parts = _extract_shapes_text(slide.shapes)
            if getattr(slide, "has_notes_slide", False):
                try:
                    notes = slide.notes_slide.notes_text_frame.text.strip()
                    if notes:
                        parts.append(notes)
                except Exception:
                    pass
            if parts:
                slide_texts.append("\n".join(parts))
        return "\n\n".join(slide_texts).strip()
    except Exception:
        # Fallback to standard library Zip/XML parsing for PPTX
        try:
            with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
                slide_files = sorted(
                    [name for name in zf.namelist() if name.startswith("ppt/slides/slide") and name.endswith(".xml")],
                    key=lambda n: int("".join(filter(str.isdigit, n)) or 0)
                )
                slides_out = []
                for sf in slide_files:
                    xml_content = zf.read(sf)
                    tree = ET.fromstring(xml_content)
                    texts = [elem.text.strip() for elem in tree.iter() if elem.tag.endswith("}t") and elem.text and elem.text.strip()]
                    if texts:
                        slides_out.append(" ".join(texts))
                return "\n\n".join(slides_out).strip()
        except Exception as err:
            raise ValueError(f"Could not parse PPTX file '{filename}': {err}")


def _extract_legacy_ppt_text(file_bytes: bytes, filename: str) -> str:
    """Extract text from legacy binary .ppt (PowerPoint 97-2003) files."""
    # If the file is actually a ZIP-based PPTX with a .ppt extension, parse as PPTX
    if zipfile.is_zipfile(io.BytesIO(file_bytes)):
        return _extract_pptx_text(file_bytes, filename)

    import struct
    chunks = []
    data = file_bytes
    i = 0
    n = len(data)
    # Scan PowerPoint binary record headers for TextCharsAtom (0x0FA0) and TextBytesAtom (0x0FA8)
    while i + 8 <= n:
        rec_ver_inst, rec_type, rec_len = struct.unpack_from("<HHI", data, i)
        if rec_type in (0x0FA0, 0x0FA8) and 0 < rec_len <= n - (i + 8):
            payload = data[i + 8 : i + 8 + rec_len]
            if rec_type == 0x0FA0 and rec_len % 2 == 0:
                txt = payload.decode("utf-16le", errors="ignore")
            else:
                txt = payload.decode("cp1252", errors="ignore")
            txt = txt.replace("\r", "\n").replace("\x0b", "\n").strip()
            # Keep meaningful printable text segments
            if txt and sum(ch.isprintable() or ch in "\n\t" for ch in txt) / max(len(txt), 1) > 0.85:
                chunks.append(txt)
            i += 8 + rec_len
        else:
            i += 1

    if chunks:
        return "\n".join(chunks).strip()

    raise ValueError(f"Could not extract readable text from legacy PPT file '{filename}'. Please save as .pptx or .pdf and retry.")


def extract_resume_text(file_bytes: bytes, filename: str) -> str:
    """Extract plain text from an uploaded PDF, DOCX, DOC, PPTX, PPT, or TXT file."""
    if not filename:
        return ""
        
    ext = os.path.splitext(filename)[1].lower()
    
    if ext == ".pdf":
        try:
            doc = fitz.open(stream=file_bytes, filetype="pdf")
            pages = [doc[i].get_text() for i in range(len(doc))]
            return "\n".join(pages).strip()
        except Exception as err:
            raise ValueError(f"Could not parse PDF file '{filename}': {err}")
        
    elif ext == ".docx":
        # First try python-docx if installed
        try:
            import docx
            doc = docx.Document(io.BytesIO(file_bytes))
            paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
            return "\n".join(paragraphs).strip()
        except Exception:
            # Fallback to standard library Zip/XML parsing for DOCX
            try:
                with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
                    xml_content = zf.read("word/document.xml")
                    tree = ET.fromstring(xml_content)
                    texts = [elem.text for elem in tree.iter() if elem.tag.endswith("t") and elem.text]
                    return " ".join(texts).strip()
            except Exception as err:
                raise ValueError(f"Could not parse DOCX file '{filename}': {err}")

    elif ext == ".pptx":
        return _extract_pptx_text(file_bytes, filename)

    elif ext == ".ppt":
        return _extract_legacy_ppt_text(file_bytes, filename)

    elif ext in (".txt", ".doc"):
        try:
            return file_bytes.decode("utf-8", errors="replace").strip()
        except Exception as err:
            raise ValueError(f"Could not parse text file '{filename}': {err}")
        
    else:
        raise ValueError(f"Unsupported file type '{ext}'. Please upload a PDF, DOCX, PPTX, PPT, or TXT file.")