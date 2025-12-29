
import os
import json
import base64
import google.generativeai as genai

class GeminiService:
    def __init__(self, api_key=None):
        if not api_key:
            # Fallback to env var or user providing it later via some config
            api_key = os.environ.get("GOOGLE_API_KEY")
        
        if api_key:
            genai.configure(api_key=api_key)
            self.model = genai.GenerativeModel('gemini-1.5-flash-latest')
        else:
            print("Warning: No Google API Key found.")
            self.model = None

    def solve_captcha(self, image_path, prompt_text):
        if not self.model:
            print("Gemini model not initialized.")
            return None

        if not os.path.exists(image_path):
            print(f"Image not found: {image_path}")
            return None

        # Prepare input
        # Gemini Python SDK supports PIL images or path directly usually, 
        # but let's use the standard method of uploading or passing data.
        # For 'gemini-1.5-flash', we can pass PIL Image.
        try:
            import PIL.Image
            img = PIL.Image.open(image_path)
        except ImportError:
            print("PIL not installed. Please install pillow.")
            return None
            
        try:
            # Construct the prompt
            # We want JSON output.
            full_prompt = prompt_text + "\n\nRETURN JSON ONLY."
            
            response = self.model.generate_content([full_prompt, img])
            
            # Parse response
            text_resp = response.text
            # Clean up potential markdown code blocks
            if "```json" in text_resp:
                text_resp = text_resp.split("```json")[1].split("```")[0].strip()
            elif "```" in text_resp:
                 text_resp = text_resp.split("```")[1].split("```")[0].strip()
                 
            return json.loads(text_resp)
        except Exception as e:
            print(f"Error calling Gemini: {e}")
            return None
