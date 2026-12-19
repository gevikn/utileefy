"""PDF Layer Detection Module

Detects and enumerates Optional Content Groups (OCGs) in PDF documents.
"""

import logging
from pathlib import Path
from typing import List, Dict, Any, Optional
from dataclasses import dataclass, asdict

try:
    import pikepdf
except ImportError:
    pikepdf = None

logger = logging.getLogger(__name__)


@dataclass
class LayerInfo:
    """Information about a PDF layer (OCG)"""
    name: str
    ocg_ref: str
    visible: bool
    printable: bool
    locked: bool = False
    intent: Optional[str] = None
    usage: Optional[str] = None
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary"""
        return asdict(self)


@dataclass
class LayerGroup:
    """Information about a layer group"""
    name: str
    layers: List[str]
    order: int
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary"""
        return asdict(self)


class LayerDetector:
    """Detects and analyzes PDF layers (Optional Content Groups)"""
    
    def __init__(self, pdf_path: Path):
        """
        Initialize layer detector.
        
        Args:
            pdf_path: Path to PDF file
            
        Raises:
            ImportError: If pikepdf is not installed
            FileNotFoundError: If PDF file doesn't exist
        """
        if pikepdf is None:
            raise ImportError(
                "pikepdf is required for layer detection. Install with: pip install pikepdf"
            )
        
        if not pdf_path.exists():
            raise FileNotFoundError(f"PDF file not found: {pdf_path}")
        
        self.pdf_path = pdf_path
        self.pdf = None
        self.layers: List[LayerInfo] = []
        self.layer_groups: List[LayerGroup] = []
        
    def __enter__(self):
        """Context manager entry"""
        self.pdf = pikepdf.open(self.pdf_path)
        return self
        
    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit"""
        if self.pdf:
            self.pdf.close()
    
    def detect_layers(self) -> List[LayerInfo]:
        """
        Detect all layers in the PDF.
        
        Returns:
            List of LayerInfo objects
        """
        if not self.pdf:
            raise RuntimeError("PDF not opened. Use context manager or call open() first")
        
        self.layers = []
        
        # Check if PDF has Optional Content
        if '/OCProperties' not in self.pdf.Root:
            logger.info("PDF does not contain any layers (Optional Content Groups)")
            return self.layers
        
        oc_properties = self.pdf.Root.OCProperties
        
        # Get all OCGs (Optional Content Groups)
        if '/OCGs' in oc_properties:
            ocgs = oc_properties.OCGs
            
            if not isinstance(ocgs, list):
                ocgs = [ocgs]
            
            for idx, ocg in enumerate(ocgs):
                try:
                    layer_info = self._parse_ocg(ocg, idx)
                    if layer_info:
                        self.layers.append(layer_info)
                except Exception as e:
                    logger.warning(f"Error parsing OCG {idx}: {e}")
        
        # Parse layer order and groups from D (Default) configuration
        if '/D' in oc_properties:
            self._parse_layer_order(oc_properties.D)
        
        logger.info(f"Detected {len(self.layers)} layers in PDF")
        return self.layers
    
    def _parse_ocg(self, ocg, idx: int) -> Optional[LayerInfo]:
        """
        Parse an Optional Content Group.
        
        Args:
            ocg: OCG object from PDF
            idx: Index of the OCG
            
        Returns:
            LayerInfo object or None
        """
        try:
            # Get OCG name
            name = str(ocg.Name) if '/Name' in ocg else f"Layer_{idx}"
            
            # Get OCG reference
            ocg_ref = str(ocg.objgen)
            
            # Determine visibility (default is visible)
            visible = True
            
            # Determine printability
            printable = True
            if '/Usage' in ocg:
                usage = ocg.Usage
                if '/Print' in usage:
                    print_dict = usage.Print
                    if '/PrintState' in print_dict:
                        printable = str(print_dict.PrintState) == '/ON'
            
            # Get intent
            intent = None
            if '/Intent' in ocg:
                intent_obj = ocg.Intent
                if isinstance(intent_obj, list):
                    intent = ', '.join(str(i) for i in intent_obj)
                else:
                    intent = str(intent_obj)
            
            # Get usage info
            usage_info = None
            if '/Usage' in ocg:
                usage_info = str(ocg.Usage)
            
            return LayerInfo(
                name=name,
                ocg_ref=ocg_ref,
                visible=visible,
                printable=printable,
                intent=intent,
                usage=usage_info
            )
        except Exception as e:
            logger.error(f"Error parsing OCG: {e}")
            return None
    
    def _parse_layer_order(self, d_config):
        """
        Parse layer order from Default configuration.
        
        Args:
            d_config: D (Default) configuration dictionary
        """
        try:
            if '/Order' in d_config:
                order = d_config.Order
                self._parse_order_array(order, 0)
        except Exception as e:
            logger.warning(f"Error parsing layer order: {e}")
    
    def _parse_order_array(self, order_array, depth: int):
        """
        Recursively parse order array to find layer groups.
        
        Args:
            order_array: Order array from OCProperties
            depth: Current depth in hierarchy
        """
        # This is a simplified parser - full implementation would handle nested groups
        pass
    
    def get_layer_summary(self) -> Dict[str, Any]:
        """
        Get a summary of layers in the PDF.
        
        Returns:
            Dictionary with layer summary
        """
        if not self.layers:
            self.detect_layers()
        
        return {
            'total_layers': len(self.layers),
            'visible_layers': sum(1 for l in self.layers if l.visible),
            'printable_layers': sum(1 for l in self.layers if l.printable),
            'layers': [layer.to_dict() for layer in self.layers],
            'groups': [group.to_dict() for group in self.layer_groups]
        }
    
    def has_layers(self) -> bool:
        """
        Check if PDF has any layers.
        
        Returns:
            True if PDF has layers, False otherwise
        """
        if not self.pdf:
            raise RuntimeError("PDF not opened")
        
        return '/OCProperties' in self.pdf.Root and '/OCGs' in self.pdf.Root.OCProperties


def detect_pdf_layers(pdf_path: Path) -> List[LayerInfo]:
    """
    Convenience function to detect layers in a PDF.
    
    Args:
        pdf_path: Path to PDF file
        
    Returns:
        List of LayerInfo objects
    """
    with LayerDetector(pdf_path) as detector:
        return detector.detect_layers()


def get_layer_summary(pdf_path: Path) -> Dict[str, Any]:
    """
    Convenience function to get layer summary.
    
    Args:
        pdf_path: Path to PDF file
        
    Returns:
        Dictionary with layer summary
    """
    with LayerDetector(pdf_path) as detector:
        return detector.get_layer_summary()
