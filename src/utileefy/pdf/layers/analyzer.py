"""PDF Content Analyzer for Layer Extraction Planning

Analyzes PDF structure to determine optimal layer extraction strategy
for translation and unit conversion workflows.
"""

import logging
from pathlib import Path
from typing import Dict, List, Any, Tuple
from dataclasses import dataclass, asdict
import re

try:
    import pikepdf
except ImportError:
    pikepdf = None

logger = logging.getLogger(__name__)


@dataclass
class ContentElement:
    """Represents a content element in the PDF"""
    type: str  # text, line, image, path
    content: str
    bbox: Tuple[float, float, float, float]  # x1, y1, x2, y2
    page: int
    font_name: str = None
    font_size: float = None
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ContentAnalysis:
    """Analysis results for PDF content"""
    total_pages: int
    text_elements: List[ContentElement]
    dimensional_text: List[ContentElement]
    descriptive_text: List[ContentElement]
    graphics_count: int
    images_count: int
    has_searchable_text: bool
    unit_types: List[str]
    languages_detected: List[str]
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'total_pages': self.total_pages,
            'text_elements_count': len(self.text_elements),
            'dimensional_text_count': len(self.dimensional_text),
            'descriptive_text_count': len(self.descriptive_text),
            'graphics_count': self.graphics_count,
            'images_count': self.images_count,
            'has_searchable_text': self.has_searchable_text,
            'unit_types': self.unit_types,
            'languages_detected': self.languages_detected,
            'text_elements': [e.to_dict() for e in self.text_elements[:50]],  # Sample
            'dimensional_text': [e.to_dict() for e in self.dimensional_text[:20]],
            'descriptive_text': [e.to_dict() for e in self.descriptive_text[:20]],
        }


class PDFContentAnalyzer:
    """Analyzes PDF content structure for layer extraction planning"""
    
    # Patterns for dimensional text
    DIMENSION_PATTERNS = [
        r'\d+\.?\d*\s*(?:IN|INCH|INCHES|")',  # Imperial inches
        r'\d+\.?\d*\s*(?:FT|FOOT|FEET|\')',   # Imperial feet
        r'\d+\.?\d*\s*(?:MM|MILLIMETER)',      # Metric mm
        r'\d+\.?\d*\s*(?:CM|CENTIMETER)',      # Metric cm
        r'\d+\.?\d*\s*(?:M|METER)',            # Metric m
        r'\d+\.?\d*\s*X\s*\d+\.?\d*',          # Dimensions like "5.5 X 3.2"
        r'Ø\s*\d+\.?\d*',                       # Diameter
        r'R\s*\d+\.?\d*',                       # Radius
    ]
    
    # Patterns for technical/reference text
    TECHNICAL_PATTERNS = [
        r'^[A-Z]\d+$',                          # Reference designators (A1, B2)
        r'^\d+$',                               # Item numbers
        r'^REV\s+[A-Z0-9]+',                    # Revision codes
        r'^PART\s+NO',                          # Part numbers
        r'^DWG\s+NO',                           # Drawing numbers
    ]
    
    def __init__(self, pdf_path: Path):
        """
        Initialize analyzer.
        
        Args:
            pdf_path: Path to PDF file
        """
        if pikepdf is None:
            raise ImportError("pikepdf is required. Install with: pip install pikepdf")
        
        if not pdf_path.exists():
            raise FileNotFoundError(f"PDF file not found: {pdf_path}")
        
        self.pdf_path = pdf_path
        self.pdf = None
    
    def __enter__(self):
        """Context manager entry"""
        self.pdf = pikepdf.open(self.pdf_path)
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit"""
        if self.pdf:
            self.pdf.close()
    
    def analyze(self) -> ContentAnalysis:
        """
        Analyze PDF content structure.
        
        Returns:
            ContentAnalysis object with analysis results
        """
        if not self.pdf:
            raise RuntimeError("PDF not opened. Use context manager.")
        
        logger.info(f"Analyzing PDF: {self.pdf_path.name}")
        
        text_elements = []
        dimensional_text = []
        descriptive_text = []
        graphics_count = 0
        images_count = 0
        unit_types = set()
        
        total_pages = len(self.pdf.pages)
        
        for page_num, page in enumerate(self.pdf.pages, 1):
            logger.debug(f"Analyzing page {page_num}/{total_pages}")
            
            # Extract text with positions
            try:
                page_text_elements = self._extract_text_elements(page, page_num)
                text_elements.extend(page_text_elements)
                
                # Classify text elements
                for elem in page_text_elements:
                    if self._is_dimensional_text(elem.content):
                        dimensional_text.append(elem)
                        units = self._extract_units(elem.content)
                        unit_types.update(units)
                    elif not self._is_technical_reference(elem.content):
                        descriptive_text.append(elem)
                
            except Exception as e:
                logger.warning(f"Error extracting text from page {page_num}: {e}")
            
            # Count graphics and images
            try:
                graphics, images = self._count_graphics_and_images(page)
                graphics_count += graphics
                images_count += images
            except Exception as e:
                logger.warning(f"Error counting graphics on page {page_num}: {e}")
        
        has_searchable_text = len(text_elements) > 0
        
        analysis = ContentAnalysis(
            total_pages=total_pages,
            text_elements=text_elements,
            dimensional_text=dimensional_text,
            descriptive_text=descriptive_text,
            graphics_count=graphics_count,
            images_count=images_count,
            has_searchable_text=has_searchable_text,
            unit_types=sorted(list(unit_types)),
            languages_detected=['English']  # TODO: Add language detection
        )
        
        logger.info(f"Analysis complete:")
        logger.info(f"  Total text elements: {len(text_elements)}")
        logger.info(f"  Dimensional text: {len(dimensional_text)}")
        logger.info(f"  Descriptive text: {len(descriptive_text)}")
        logger.info(f"  Graphics: {graphics_count}")
        logger.info(f"  Images: {images_count}")
        logger.info(f"  Unit types: {unit_types}")
        
        return analysis
    
    def _extract_text_elements(self, page, page_num: int) -> List[ContentElement]:
        """Extract text elements with positions from a page"""
        elements = []
        
        # This is a simplified extraction
        # In production, you'd use a proper PDF text extraction library
        # that preserves positioning information
        
        try:
            # Get page content stream
            if '/Contents' in page:
                # Extract text using pikepdf's text extraction
                # Note: This is basic - pdfplumber (a dependency) could do better
                text_content = self._extract_page_text(page)
                
                if text_content:
                    # Split into lines and create elements
                    lines = text_content.split('\n')
                    for idx, line in enumerate(lines):
                        line = line.strip()
                        if line:
                            elem = ContentElement(
                                type='text',
                                content=line,
                                bbox=(0, idx * 12, 100, (idx + 1) * 12),  # Placeholder
                                page=page_num,
                                font_name='Unknown',
                                font_size=12.0
                            )
                            elements.append(elem)
        except Exception as e:
            logger.debug(f"Error extracting text elements: {e}")
        
        return elements
    
    def _extract_page_text(self, page) -> str:
        """Extract text from a page"""
        try:
            # Use pikepdf's basic text extraction
            # For better results, integrate pdfplumber
            if '/Contents' in page:
                contents = page.Contents
                if hasattr(contents, 'read_bytes'):
                    content_bytes = contents.read_bytes()
                    # Very basic text extraction - just for demo
                    text = content_bytes.decode('latin-1', errors='ignore')
                    # Extract text between parentheses (Tj operators)
                    import re
                    text_matches = re.findall(r'\((.*?)\)', text)
                    return '\n'.join(text_matches)
        except Exception as e:
            logger.debug(f"Error extracting page text: {e}")
        
        return ""
    
    def _is_dimensional_text(self, text: str) -> bool:
        """Check if text contains dimensional information"""
        text_upper = text.upper()
        for pattern in self.DIMENSION_PATTERNS:
            if re.search(pattern, text_upper):
                return True
        return False
    
    def _is_technical_reference(self, text: str) -> bool:
        """Check if text is a technical reference (should not be translated)"""
        text_upper = text.upper().strip()
        for pattern in self.TECHNICAL_PATTERNS:
            if re.match(pattern, text_upper):
                return True
        return False
    
    def _extract_units(self, text: str) -> List[str]:
        """Extract unit types from text"""
        units = []
        text_upper = text.upper()
        
        unit_keywords = ['IN', 'INCH', 'FT', 'FOOT', 'MM', 'CM', 'M', 'METER']
        for unit in unit_keywords:
            if unit in text_upper:
                units.append(unit)
        
        return units
    
    def _count_graphics_and_images(self, page) -> Tuple[int, int]:
        """Count graphics and images on a page"""
        graphics = 0
        images = 0
        
        try:
            # Count XObjects (images)
            if '/Resources' in page and '/XObject' in page.Resources:
                xobjects = page.Resources.XObject
                for name in xobjects:
                    xobj = xobjects[name]
                    if '/Subtype' in xobj:
                        if xobj.Subtype == '/Image':
                            images += 1
            
            # Graphics would require parsing the content stream
            # This is a placeholder
            graphics = 1  # Assume at least some graphics
            
        except Exception as e:
            logger.debug(f"Error counting graphics/images: {e}")
        
        return graphics, images
    
    def suggest_layers(self) -> Dict[str, Any]:
        """
        Suggest layer structure based on analysis.
        
        Returns:
            Dictionary with suggested layer structure
        """
        analysis = self.analyze()
        
        suggestions = {
            'recommended_layers': [],
            'rationale': {},
            'workflow': []
        }
        
        # Layer 1: Dimensional Text
        if analysis.dimensional_text:
            suggestions['recommended_layers'].append({
                'name': 'Dimensions',
                'content_type': 'text',
                'element_count': len(analysis.dimensional_text),
                'processing': 'unit_conversion',
                'priority': 1
            })
            suggestions['rationale']['Dimensions'] = (
                f"Found {len(analysis.dimensional_text)} dimensional text elements. "
                f"Units detected: {', '.join(analysis.unit_types)}. "
                "These should be converted between imperial and metric."
            )
        
        # Layer 2: Descriptive Text
        if analysis.descriptive_text:
            suggestions['recommended_layers'].append({
                'name': 'Descriptive_Text',
                'content_type': 'text',
                'element_count': len(analysis.descriptive_text),
                'processing': 'translation',
                'priority': 2
            })
            suggestions['rationale']['Descriptive_Text'] = (
                f"Found {len(analysis.descriptive_text)} descriptive text elements. "
                "These should be translated to target language."
            )
        
        # Layer 3: Graphics
        if analysis.graphics_count > 0:
            suggestions['recommended_layers'].append({
                'name': 'Graphics',
                'content_type': 'vector',
                'element_count': analysis.graphics_count,
                'processing': 'preserve',
                'priority': 3
            })
            suggestions['rationale']['Graphics'] = (
                f"Found {analysis.graphics_count} graphic elements. "
                "These should be preserved as-is (dimension lines, borders, shapes)."
            )
        
        # Layer 4: Images
        if analysis.images_count > 0:
            suggestions['recommended_layers'].append({
                'name': 'Images',
                'content_type': 'raster',
                'element_count': analysis.images_count,
                'processing': 'preserve',
                'priority': 4
            })
            suggestions['rationale']['Images'] = (
                f"Found {analysis.images_count} embedded images. "
                "These should be preserved as-is (logos, photos)."
            )
        
        # Workflow suggestions
        suggestions['workflow'] = [
            "1. Extract content into separate layers",
            "2. Process Dimensions layer: Convert units (imperial ↔ metric)",
            "3. Process Descriptive_Text layer: Translate to target language",
            "4. Preserve Graphics and Images layers unchanged",
            "5. Reconstruct PDF with all layers",
            "6. Optional: Create multiple output variants (one per language/unit system)"
        ]
        
        return suggestions


def analyze_pdf(pdf_path: Path) -> ContentAnalysis:
    """
    Convenience function to analyze a PDF.
    
    Args:
        pdf_path: Path to PDF file
        
    Returns:
        ContentAnalysis object
    """
    with PDFContentAnalyzer(pdf_path) as analyzer:
        return analyzer.analyze()


def suggest_layer_structure(pdf_path: Path) -> Dict[str, Any]:
    """
    Convenience function to get layer suggestions.
    
    Args:
        pdf_path: Path to PDF file
        
    Returns:
        Dictionary with layer suggestions
    """
    with PDFContentAnalyzer(pdf_path) as analyzer:
        return analyzer.suggest_layers()
