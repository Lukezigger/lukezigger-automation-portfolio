"""Workbook parser for LukeZigger Adobe Automation Agent."""

import re
from pathlib import Path
from typing import Dict, List, Any, Optional
import openpyxl


class PromptWorkbook:
    """Handles reading and validating prompts from the local Excel workbook."""

    EXPECTED_COLUMNS = {
        "image_prompt": ["prompt for image generation", "image prompt", "prompt", "generation prompt"],
        "message_text": ["message text", "message", "text"],
        "icon_keyword": ["text for icon", "icon", "icon text", "keyword", "icon keyword"]
    }

    def __init__(self, file_path: str = "Prompt Excel - Team Client.xlsx"):
        self.file_path = Path(file_path)
        if not self.file_path.exists():
            raise FileNotFoundError(f"Workbook not found at: {self.file_path.resolve()}")

    def _normalize_header(self, header_val: Any) -> str:
        """Normalize header string for fuzzy matching."""
        if not header_val:
            return ""
        # Strip and lower-case
        text = str(header_val).strip().lower()
        # Remove extra whitespace and special characters
        text = re.sub(r"\s+", " ", text)
        return text

    def _map_columns(self, header_row: List[Any]) -> Dict[str, int]:
        """Map canonical column names to column indices (0-indexed)."""
        mapping: Dict[str, int] = {}
        for idx, cell_val in enumerate(header_row):
            norm = self._normalize_header(cell_val)
            for canon_key, aliases in self.EXPECTED_COLUMNS.items():
                if canon_key not in mapping:
                    for alias in aliases:
                        if norm == alias or alias in norm:
                            mapping[canon_key] = idx
                            break
        
        # Fallback if standard headers match positions
        if "image_prompt" not in mapping and len(header_row) > 0:
            mapping["image_prompt"] = 0
        if "message_text" not in mapping and len(header_row) > 1:
            mapping["message_text"] = 1
        if "icon_keyword" not in mapping and len(header_row) > 2:
            mapping["icon_keyword"] = 2

        return mapping

    def inspect_workbook(self) -> Dict[str, Any]:
        """Inspect all sheets, headers, and total row counts without reading full data."""
        wb = openpyxl.load_workbook(self.file_path, read_only=True, data_only=True)
        sheet_summaries = {}
        total_rows = 0

        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows_iter = ws.iter_rows(values_only=True)
            try:
                first_row = next(rows_iter, None)
            except StopIteration:
                first_row = None

            header_list = list(first_row) if first_row else []
            col_map = self._map_columns(header_list)

            # Count non-empty data rows
            count = 0
            for r in rows_iter:
                if r and any(c is not None and str(c).strip() != "" for c in r):
                    count += 1
            
            sheet_summaries[sheet_name] = {
                "header_row": header_list,
                "column_mapping": col_map,
                "data_row_count": count
            }
            total_rows += count

        wb.close()
        return {
            "sheets": wb.sheetnames,
            "total_prompts": total_rows,
            "sheet_details": sheet_summaries
        }

    def load_prompts(self, sheet_name: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Load prompt records from specified sheet or all sheets.
        Returns list of dicts:
        {
            'sheet_name': str,
            'row_index': int,
            'image_prompt': str,
            'message_text': str,
            'icon_keyword': str
        }
        """
        wb = openpyxl.load_workbook(self.file_path, read_only=True, data_only=True)
        sheets_to_process = [sheet_name] if sheet_name else wb.sheetnames
        all_prompts: List[Dict[str, Any]] = []

        for s_name in sheets_to_process:
            if s_name not in wb.sheetnames:
                continue
            ws = wb[s_name]
            rows = ws.iter_rows(values_only=True)
            
            try:
                first_row = next(rows, None)
            except StopIteration:
                continue

            if not first_row:
                continue

            col_map = self._map_columns(list(first_row))
            img_idx = col_map.get("image_prompt", 0)
            msg_idx = col_map.get("message_text", 1)
            icon_idx = col_map.get("icon_keyword", 2)

            for row_idx, row in enumerate(rows, start=2):
                if not row or all(v is None for v in row):
                    continue

                img_prompt = str(row[img_idx]).strip() if img_idx < len(row) and row[img_idx] is not None else ""
                msg_text = str(row[msg_idx]).strip() if msg_idx < len(row) and row[msg_idx] is not None else ""
                icon_kw = str(row[icon_idx]).strip() if icon_idx < len(row) and row[icon_idx] is not None else ""

                if img_prompt and msg_text:
                    all_prompts.append({
                        "sheet_name": s_name,
                        "row_index": row_idx,
                        "image_prompt": img_prompt,
                        "message_text": msg_text,
                        "icon_keyword": icon_kw
                    })

        wb.close()
        return all_prompts
