    #!/usr/bin/env python3
"""
Image Translator using OpenAI Image Edit API

Translates text in images, converts dimensions, or applies other transformations
using OpenAI's gpt-image-1 model.
"""

import json
import logging
from pathlib import Path
from typing import Optional, Dict, Any
import base64

import requests

from utileefy.runctx import redact  # Django-free: this module is used from the CLI too

logger = logging.getLogger(__name__)


class ImageTranslator:
    """Translator for images using OpenAI Image Edit API"""
    
    def __init__(self, api_key: Optional[str] = None, model: str = "gpt-image-1.5"):
        """
        Initialize the image translator.
        
        Args:
            api_key: OpenAI API key (defaults to the run's key, utileefy.runctx: OPENAI_API_KEY outside a run)
            model: Model to use - dall-e-2, gpt-image-1, gpt-image-1.5, gpt-image-1-mini (default: gpt-image-1.5)
        """
        from utileefy import runctx

        self.api_key = api_key or runctx.openai_key()
        if not self.api_key:
            raise ValueError("OpenAI API key not found. Add yours on Settings, or set OPENAI_API_KEY.")
        
        self.model = model
        self.api_url = "https://api.openai.com/v1/images/edits"
    
    def translate_image(
        self,
        image_path: Path,
        prompt: str,
        quality: str = "high",
        style: Optional[str] = None,
        output_path: Optional[Path] = None
    ) -> Dict[str, Any]:
        """
        Translate/transform an image using OpenAI Image Edit API.
        
        Args:
            image_path: Path to input image file
            prompt: Transformation prompt
            quality: Quality level
                - For gpt-image-1/gpt-image-1-mini: low, medium, high (default: high)
                - For dall-e-2: standard, hd (default: standard)
            style: Style parameter (DALL-E 2 only)
                - vivid: hyper-real and dramatic images
                - natural: more natural, less hyper-real images
            output_path: Optional path to save the result image
            
        Returns:
            Dictionary containing response data and output path
        """
        if not image_path.exists():
            raise FileNotFoundError(f"Image file not found: {image_path}")
        
        # Validate model
        valid_models = ["dall-e-2", "gpt-image-1", "gpt-image-1.5", "gpt-image-1-mini"]
        if self.model not in valid_models:
            raise ValueError(f"Model must be one of: {', '.join(valid_models)}. Note: dall-e-3 is not supported for image edits.")
        
        # Determine if using DALL-E 2
        is_dalle2 = self.model == "dall-e-2"
        
        # Validate quality based on model
        if is_dalle2:
            valid_qualities = ["standard", "hd"]
            if quality not in valid_qualities:
                raise ValueError(f"Quality for DALL-E 2 must be one of: {', '.join(valid_qualities)}")
        else:
            valid_qualities = ["low", "medium", "high"]
            if quality not in valid_qualities:
                raise ValueError(f"Quality for {self.model} must be one of: {', '.join(valid_qualities)}")
        
        # Validate style (DALL-E 2 only)
        if style is not None:
            if not is_dalle2:
                logger.warning(f"Style parameter is only supported for DALL-E 2, ignoring for {self.model}")
                style = None
            else:
                valid_styles = ["vivid", "natural"]
                if style not in valid_styles:
                    raise ValueError(f"Style must be one of: {', '.join(valid_styles)}")
        
        logger.info(f"Translating image: {image_path.name}")
        logger.info(f"Model: {self.model}, Quality: {quality}")
        if style:
            logger.info(f"Style: {style}")
        logger.info(f"Prompt: {prompt}")
        
        # Prepare the request
        headers = {
            "Authorization": f"Bearer {self.api_key}"
        }
        
        files = {
            "image": (image_path.name, open(image_path, "rb"), self._get_mime_type(image_path))
        }
        
        data = {
            "model": self.model,
            "prompt": prompt,
            "quality": quality,
            "response_format": "b64_json"  # Get base64 encoded response
        }
        
        # Add style parameter for DALL-E 2
        if style is not None:
            data["style"] = style
        
        try:
            logger.info("Sending request to OpenAI API...")
            response = requests.post(
                self.api_url,
                headers=headers,
                files=files,
                data=data,
                timeout=120  # 2 minute timeout for image processing
            )
            
            response.raise_for_status()
            result = response.json()
            
            logger.info("API request successful")
            
            # Extract the base64 image
            if "data" in result and len(result["data"]) > 0:
                img_b64 = result["data"][0].get("b64_json")
                
                if img_b64:
                    # Determine output path
                    if output_path is None:
                        output_path = image_path.parent / f"{image_path.stem}_translated{image_path.suffix}"
                    
                    # Decode and save the image
                    img_data = base64.b64decode(img_b64)
                    with open(output_path, "wb") as f:
                        f.write(img_data)
                    
                    logger.info(f"Translated image saved to: {output_path}")
                    
                    result_dict = {
                        "success": True,
                        "output_path": str(output_path),
                        "input_path": str(image_path),
                        "model": self.model,
                        "quality": quality,
                        "prompt": prompt,
                        "api_response": result
                    }
                    
                    if style:
                        result_dict["style"] = style
                    
                    return result_dict
                else:
                    raise ValueError("No image data in API response")
            else:
                raise ValueError("Invalid API response format")
                
        except requests.exceptions.RequestException as e:
            # OpenAI's error bodies can quote the key; anything key-shaped is blanked before logging.
            logger.error("API request failed: %s", redact(str(e)))
            if hasattr(e, 'response') and e.response is not None:
                try:
                    error_detail = json.dumps(e.response.json(), indent=2)
                except ValueError:
                    error_detail = e.response.text
                logger.error("Error details (HTTP %s): %s", e.response.status_code, redact(error_detail))
            raise
        except Exception as e:
            logger.error(f"Error processing image: {e}")
            raise
        finally:
            # Close the file handle
            if 'files' in locals():
                files['image'][1].close()
    
    def _get_mime_type(self, image_path: Path) -> str:
        """Get MIME type for image file"""
        suffix = image_path.suffix.lower()
        mime_types = {
            '.png': 'image/png',
            '.jpg': 'image/jpeg',
            '.jpeg': 'image/jpeg',
            '.gif': 'image/gif',
            '.webp': 'image/webp'
        }
        return mime_types.get(suffix, 'image/png')


def translate_image_file(
    image_path: str,
    prompt: str,
    quality: str = "high",
    style: Optional[str] = None,
    output_path: Optional[str] = None,
    model: str = "gpt-image-1",
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Convenience function to translate an image file.
    
    Args:
        image_path: Path to input image file
        prompt: Transformation prompt
        quality: Quality level
            - For gpt-image-1/gpt-image-1.5/gpt-image-1-mini: low, medium, high
            - For dall-e-2: standard, hd
        style: Style parameter (DALL-E 2 only: vivid, natural)
        output_path: Optional path to save the result
        model: OpenAI model to use (dall-e-2, gpt-image-1, gpt-image-1.5, gpt-image-1-mini)
        api_key: the OpenAI key to use (default: the run's, see ImageTranslator)
        
    Returns:
        Dictionary containing result information
    """
    translator = ImageTranslator(api_key=api_key, model=model)
    
    input_path = Path(image_path)
    out_path = Path(output_path) if output_path else None
    
    return translator.translate_image(
        image_path=input_path,
        prompt=prompt,
        quality=quality,
        style=style,
        output_path=out_path
    )
