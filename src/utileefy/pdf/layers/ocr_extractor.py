"""OCR-based text extraction with position tracking

Extracts text from scanned PDFs with bounding box information
for precise text replacement and translation workflows.
"""

import logging
from pathlib import Path
from typing import List, Dict, Any, Tuple, Optional
from dataclasses import dataclass, asdict
import re
import json

try:
    from PIL import Image, ImageOps, ImageFilter
except ImportError:
    Image = None
    ImageOps = None
    ImageFilter = None

try:
    import pytesseract
except ImportError:
    pytesseract = None

from utileefy.pdf.render import render_all as pdf2image_convert

logger = logging.getLogger(__name__)


@dataclass
class TextBox:
    """Represents extracted text with position information"""
    text: str
    confidence: float
    bbox: Tuple[int, int, int, int]  # x, y, width, height
    page: int
    text_type: str = "unknown"  # dimensional, descriptive, technical
    
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
    
    @property
    def center(self) -> Tuple[int, int]:
        """Get center point of bounding box"""
        x, y, w, h = self.bbox
        return (x + w // 2, y + h // 2)


@dataclass
class OCRResult:
    """Complete OCR extraction result"""
    pdf_path: str
    total_pages: int
    text_boxes: List[TextBox]
    dimensional_boxes: List[TextBox]
    descriptive_boxes: List[TextBox]
    technical_boxes: List[TextBox]
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'pdf_path': self.pdf_path,
            'total_pages': self.total_pages,
            'total_text_boxes': len(self.text_boxes),
            'dimensional_count': len(self.dimensional_boxes),
            'descriptive_count': len(self.descriptive_boxes),
            'technical_count': len(self.technical_boxes),
            'text_boxes': [box.to_dict() for box in self.text_boxes]
        }


class OCRExtractor:
    """Extracts text from scanned PDFs using OCR with position tracking"""
    
    # Patterns for text classification
    DIMENSION_PATTERNS = [
        r'\d+\.?\d*\s*(?:IN|INCH|INCHES|")',
        r'\d+\.?\d*\s*(?:FT|FOOT|FEET|\')',
        r'\d+\.?\d*\s*(?:MM|MILLIMETER)',
        r'\d+\.?\d*\s*(?:CM|CENTIMETER)',
        r'\d+\.?\d*\s*(?:M|METER)',
        r'\d+\.?\d*\s*X\s*\d+\.?\d*',
        r'Ø\s*\d+\.?\d*',
        r'R\s*\d+\.?\d*',
        r'^\d+\.?\d*$',  # Just numbers
    ]
    
    TECHNICAL_PATTERNS = [
        r'^[A-Z]\d+$',
        r'^\d+$',
        r'^REV\s+[A-Z0-9]+',
        r'^PART\s+NO',
        r'^DWG\s+NO',
        r'^ITEM\s+\d+',
    ]
    
    def __init__(self, pdf_path: Path, dpi: int = 300, enhance_contrast: bool = False, denoise: bool = False):
        """
        Initialize OCR extractor with optional preprocessing.
        
        Args:
            pdf_path: Path to PDF file
            dpi: DPI for PDF to image conversion (default: 300)
            enhance_contrast: Apply contrast stretching (helps faint text)
            denoise: Apply noise reduction (helps remove speckles)
        """
        if pytesseract is None:
            raise ImportError(
                "pytesseract is required. Install with: pip install pytesseract\n"
                "Also install Tesseract OCR: https://github.com/tesseract-ocr/tesseract"
            )
        
        if Image is None:
            raise ImportError("Pillow is required. Install with: pip install Pillow")
        
        if not pdf_path.exists():
            raise FileNotFoundError(f"PDF file not found: {pdf_path}")
        
        self.pdf_path = pdf_path
        self.dpi = dpi
        self.enhance_contrast = enhance_contrast
        self.denoise = denoise
        
        # Test if tesseract is available
        try:
            pytesseract.get_tesseract_version()
        except Exception as e:
            raise RuntimeError(
                f"Tesseract OCR not found or not working: {e}\n"
                "Install from: https://github.com/tesseract-ocr/tesseract"
            )
    
    def extract(self, min_confidence: float = 60.0) -> OCRResult:
        """
        Extract text from PDF with position information.
        
        Args:
            min_confidence: Minimum confidence threshold (0-100)
            
        Returns:
            OCRResult with all extracted text boxes
        """
        logger.info(f"Converting PDF to images at {self.dpi} DPI...")
        
        # Convert PDF to images
        images = pdf2image_convert(
            str(self.pdf_path),
            dpi=self.dpi
        )
        
        total_pages = len(images)
        logger.info(f"Processing {total_pages} page(s)...")
        
        all_text_boxes = []
        
        for page_num, image in enumerate(images, 1):
            logger.info(f"OCR processing page {page_num}/{total_pages}...")
            
            # Preprocess image if requested
            if self.enhance_contrast or self.denoise:
                image = self._preprocess_image(image)
            
            # Extract text with bounding boxes
            page_boxes = self._extract_from_image(image, page_num, min_confidence)
            all_text_boxes.extend(page_boxes)
            
            logger.info(f"  Found {len(page_boxes)} text elements")
        
        # Classify text boxes
        dimensional_boxes = []
        descriptive_boxes = []
        technical_boxes = []
        
        for box in all_text_boxes:
            text_type = self._classify_text(box.text)
            box.text_type = text_type
            
            if text_type == "dimensional":
                dimensional_boxes.append(box)
            elif text_type == "technical":
                technical_boxes.append(box)
            else:
                descriptive_boxes.append(box)
        
        result = OCRResult(
            pdf_path=str(self.pdf_path),
            total_pages=total_pages,
            text_boxes=all_text_boxes,
            dimensional_boxes=dimensional_boxes,
            descriptive_boxes=descriptive_boxes,
            technical_boxes=technical_boxes
        )
        
        logger.info(f"\nOCR Extraction Complete:")
        logger.info(f"  Total text boxes: {len(all_text_boxes)}")
        logger.info(f"  Dimensional: {len(dimensional_boxes)}")
        logger.info(f"  Descriptive: {len(descriptive_boxes)}")
        logger.info(f"  Technical: {len(technical_boxes)}")
        
        return result
    
    def _preprocess_image(self, image: Image.Image) -> Image.Image:
        """Apply requested image preprocessing"""
        if self.enhance_contrast:
            # Convert to grayscale and apply contrast stretching
            image = image.convert('L')
            image = ImageOps.autocontrast(image, cutoff=2)
            
        if self.denoise:
            # Simple noise reduction using median filter
            image = image.filter(ImageFilter.MedianFilter(size=3))
            
        return image
    
    def _extract_from_image(
        self,
        image: Image.Image,
        page_num: int,
        min_confidence: float
    ) -> List[TextBox]:
        """Extract text boxes from a single image"""
        text_boxes = []
        
        # Get detailed OCR data with bounding boxes
        # Using default Tesseract settings (PSM 3 - fully automatic page segmentation)
        # which works best for this type of technical drawing
        ocr_data = pytesseract.image_to_data(
            image,
            output_type=pytesseract.Output.DICT
        )
        
        # Process each detected text element
        n_boxes = len(ocr_data['text'])
        for i in range(n_boxes):
            text = ocr_data['text'][i].strip()
            conf = float(ocr_data['conf'][i])
            
            # Skip empty text or low confidence
            if not text or conf < min_confidence:
                continue
            
            # Get bounding box
            x = ocr_data['left'][i]
            y = ocr_data['top'][i]
            w = ocr_data['width'][i]
            h = ocr_data['height'][i]
            
            text_box = TextBox(
                text=text,
                confidence=conf,
                bbox=(x, y, w, h),
                page=page_num
            )
            
            text_boxes.append(text_box)
        
        return text_boxes
    
    def _classify_text(self, text: str) -> str:
        """Classify text as dimensional, technical, or descriptive"""
        text_upper = text.upper().strip()
        
        # Check if dimensional
        for pattern in self.DIMENSION_PATTERNS:
            if re.search(pattern, text_upper):
                return "dimensional"
        
        # Check if technical reference
        for pattern in self.TECHNICAL_PATTERNS:
            if re.match(pattern, text_upper):
                return "technical"
        
        # Default to descriptive
        return "descriptive"
    
    def save_result(self, result: OCRResult, output_path: Path) -> None:
        """Save OCR result to JSON file"""
        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(result.to_dict(), f, indent=2, ensure_ascii=False)
        logger.info(f"OCR results saved to: {output_path}")
    
    def visualize_boxes(
        self,
        result: OCRResult,
        output_dir: Path,
        show_types: bool = True
    ) -> None:
        """
        Create visualization images with bounding boxes drawn.
        
        Args:
            result: OCR result to visualize
            output_dir: Directory to save visualization images
            show_types: Color-code boxes by type
        """
        try:
            from PIL import ImageDraw, ImageFont
        except ImportError:
            logger.error("PIL ImageDraw required for visualization")
            return
        
        output_dir.mkdir(parents=True, exist_ok=True)
        
        # Convert PDF to images again for visualization
        images = pdf2image_convert(
            str(self.pdf_path),
            dpi=self.dpi
        )
        
        # Color mapping for text types
        colors = {
            'dimensional': 'red',
            'descriptive': 'blue',
            'technical': 'green',
            'unknown': 'gray'
        }
        
        for page_num, image in enumerate(images, 1):
            draw = ImageDraw.Draw(image)
            
            # Draw boxes for this page
            page_boxes = [box for box in result.text_boxes if box.page == page_num]
            
            for box in page_boxes:
                x, y, w, h = box.bbox
                color = colors.get(box.text_type, 'gray') if show_types else 'red'
                
                # Draw rectangle
                draw.rectangle(
                    [x, y, x + w, y + h],
                    outline=color,
                    width=2
                )
                
                # Draw text label
                label = f"{box.text[:20]} ({box.confidence:.0f}%)"
                draw.text((x, y - 15), label, fill=color)
            
            # Save visualization
            output_path = output_dir / f"page_{page_num}_ocr_boxes.png"
            image.save(output_path)
            logger.info(f"Saved visualization: {output_path}")


def extract_text_with_ocr(
    pdf_path: Path,
    dpi: int = 300,
    min_confidence: float = 60.0
) -> OCRResult:
    """
    Convenience function to extract text from PDF using OCR.
    
    Args:
        pdf_path: Path to PDF file
        dpi: DPI for conversion (default: 300)
        min_confidence: Minimum confidence threshold (default: 60.0)
        
    Returns:
        OCRResult with extracted text boxes
    """
    extractor = OCRExtractor(pdf_path, dpi=dpi)
    return extractor.extract(min_confidence=min_confidence)
