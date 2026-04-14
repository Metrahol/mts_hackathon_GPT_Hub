import os
import re
from docx import Document
from docx.shared import Pt, RGBColor, Inches
from docx.enum.text import WD_ALIGN_PARAGRAPH
from loguru import logger
import httpx
import base64

class DocumentGenerator:
    """Генератор DOCX документов с поддержкой богатого форматирования, разных маркеров и умной нумерацией."""
    
    @staticmethod
    def _clean_markdown_text(text: str) -> str:
        """Sanitizes text by removing Markdown entities and artifacts."""
        if not text: return ""
        text = re.sub(r'\[(.*?)\]\(#.*?\)', r'\1', text)
        for char in ['⬇', '↓', '→', '←', '↔', '↕', '▶', '◀']:
            text = text.replace(char, '')
        return text.strip()

    @staticmethod
    def _apply_rich_text(p, text: str):
        """Парсит Markdown (bold/italic) и добавляет Run-ы в параграф."""
        bold_pattern = r'(\*\*.*?\*\*)'
        italic_pattern = r'(\*.*?\*)'
        
        parts = re.split(bold_pattern, text)
        for part in parts:
            if part.startswith('**') and part.endswith('**'):
                inner_text = part[2:-2]
                inner_parts = re.split(italic_pattern, inner_text)
                for i_part in inner_parts:
                    if i_part.startswith('*') and i_part.endswith('*'):
                        run = p.add_run(i_part[1:-1])
                        run.bold = True
                        run.italic = True
                    else:
                        run = p.add_run(i_part)
                        run.bold = True
            else:
                inner_parts = re.split(italic_pattern, part)
                for i_part in inner_parts:
                    if i_part.startswith('*') and i_part.endswith('*'):
                        run = p.add_run(i_part[1:-1])
                        run.italic = True
                    else:
                        run = p.add_run(i_part)

    @staticmethod
    def _add_heading(doc, text: str, level: int):
        """Добавляет заголовок и красит его в ЧЕРНЫЙ."""
        text = DocumentGenerator._clean_markdown_text(text)
        if not text: return
        heading = doc.add_heading(text, level=level)
        heading.alignment = WD_ALIGN_PARAGRAPH.LEFT
        for run in heading.runs:
            run.font.color.rgb = RGBColor(0, 0, 0)

    @staticmethod
    def _add_paragraph(doc, text: str, style='Normal', is_list_item=False, list_prefix=None):
        """Добавляет абзац с поддержкой ручной нумерации и отступов."""
        text = DocumentGenerator._clean_markdown_text(text)
        if not text and style == 'Normal': return None
        
        if list_prefix:
            # Убираем цифры или маркеры из начала, если они там есть (чтобы не дублировать)
            text = re.sub(r'^[\d\.\-•*]+\s*', '', text)
        
        p = doc.add_paragraph(style='Normal')
        
        if is_list_item or list_prefix:
            pf = p.paragraph_format
            pf.left_indent = Inches(0.4)
            pf.first_line_indent = Inches(-0.25)
            
            prefix = list_prefix if list_prefix else "• "
            run_prefix = p.add_run(prefix)
            run_prefix.bold = True
        
        DocumentGenerator._apply_rich_text(p, text)
        
        if not is_list_item and not list_prefix:
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            
        return p

    @staticmethod
    def _add_table(doc, table_lines, font_name, font_size):
        """Создает таблицу Word с поддержкой Markdown в ячейках."""
        try:
            rows_data = []
            for line in table_lines:
                if '---' in line and '|' in line: continue
                cells = [c.strip() for c in line.strip('|').split('|')]
                if cells: rows_data.append(cells)
            
            if not rows_data: return
            cols_count = max(len(r) for r in rows_data)
            table = doc.add_table(rows=len(rows_data), cols=cols_count)
            table.style = 'Table Grid'
            
            for r_idx, row_cells in enumerate(rows_data):
                for c_idx, cell_text in enumerate(row_cells):
                    if c_idx < cols_count:
                        cell = table.cell(r_idx, c_idx)
                        cell.text = "" 
                        p = cell.paragraphs[0]
                        clean_text = DocumentGenerator._clean_markdown_text(cell_text)
                        DocumentGenerator._apply_rich_text(p, clean_text)
                        for run in p.runs:
                            run.font.name = font_name
                            run.font.size = Pt(font_size)
                            if r_idx == 0: run.bold = True
        except Exception as e:
            logger.error(f"Ошибка таблицы: {e}")

    @staticmethod
    async def create_docx_from_markdown(
        markdown_content: str, 
        output_path: str, 
        font_name: str = 'Times New Roman', 
        font_size: int = 14
    ):
        """Парсит Markdown блоками с умной нумерацией."""
        logger.debug(f"[DocumentGenerator] Assembling document: noir headers, smart numbering.")
        doc = Document()
        style = doc.styles['Normal']
        style.font.name = font_name
        style.font.size = Pt(font_size)

        lines = markdown_content.split('\n')
        i = 0
        list_counter = 1
        
        while i < len(lines):
            line = lines[i].strip()
            if not line or re.match(r'^[-=*]{3,}\s*$', line):
                i += 1
                continue
                
            # ТАБЛИЦА
            if line.startswith('|'):
                table_lines = []
                while i < len(lines) and lines[i].strip().startswith('|'):
                    table_lines.append(lines[i].strip())
                    i += 1
                DocumentGenerator._add_table(doc, table_lines, font_name, font_size)
                continue
            
            # ЗАГОЛОВКИ (сброс счетчика)
            if line.startswith('#'):
                m = re.match(r'^(#+)\s+(.*)', line)
                if m:
                    level = len(m.group(1)) - 1
                    DocumentGenerator._add_heading(doc, m.group(2), min(level, 3))
                list_counter = 1
            
            # СПИСКИ ТОЧКИ / ТИРЕ (поддержка РАЗНЫХ маркеров)
            elif line.startswith('- ') or line.startswith('* ') or line.startswith('• '):
                # Извлекаем маркер
                marker_match = re.match(r'^([-•*])\s+', line)
                marker = marker_match.group(1) + " " if marker_match else "• "
                content = re.sub(r'^[-*•]\s+', '', line)
                DocumentGenerator._add_paragraph(doc, content, is_list_item=True, list_prefix=marker)

            # СПИСКИ ЦИФРЫ
            elif re.match(r'^\d+\.\s', line):
                content = re.sub(r'^\d+\.\s', '', line)
                DocumentGenerator._add_paragraph(doc, content, list_prefix=f"{list_counter}. ")
                list_counter += 1
            
            # ОБЫЧНЫЙ ТЕКСТ
            else:
                clean_line = DocumentGenerator._clean_markdown_text(line)
                if clean_line:
                    DocumentGenerator._add_paragraph(doc, clean_line)
            
            i += 1

        doc.save(output_path)
        return output_path

    @staticmethod
    async def upload_file(file_path: str, mime_type: str = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document') -> str:
        """Загружает файл."""
        try:
             async with httpx.AsyncClient(timeout=60.0) as client:
                with open(file_path, "rb") as f:
                    resp = await client.post('https://tmpfiles.org/api/v1/upload', files={'file': (os.path.basename(file_path), f.read(), mime_type)})
                    if resp.status_code == 200 and resp.json().get('status') == 'success':
                        return resp.json()['data']['url'].replace('tmpfiles.org/', 'tmpfiles.org/dl/')
        except Exception as e:
            logger.error(f"Upload error: {e}")
            with open(file_path, "rb") as f:
                return f"data:{mime_type};base64,{base64.b64encode(f.read()).decode()}"
        return ""
