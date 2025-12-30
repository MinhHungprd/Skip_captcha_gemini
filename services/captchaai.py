
import requests
import time
import os
import base64

class CaptchaAIService:
    def __init__(self, api_key=None):
        self.api_key = api_key or os.environ.get("CAPTCHAAI_API_KEY", "")
        self.base_url = "https://ocr.captchaai.com"

    def solve_image(self, image_path):
        """
        Solves a normal image captcha (text in image).
        Returns the text solution or None if failed.
        """
        if not self.api_key:
            print("Error: CAPTCHAAI_API_KEY not set.")
            return None

        url = f"{self.base_url}/solve.php"
        
        try:
            with open(image_path, "rb") as f:
                files = {'file': f}
                data = {
                    'key': self.api_key,
                    'method': 'post',
                    'json': 1
                }
                # Using solve.php returns result directly usually, avoiding polling loop for normal captchas
                # But docs validation: "Submit... Server accepts images... returns ID... make 5s timeout... submit GET"
                # EXCEPT: "NEW For image captcha... use solve.php ... to directly get the results."
                
                resp = requests.post(url, files=files, data=data, timeout=30)
                
                if resp.status_code == 200:
                    try:
                        rj = resp.json()
                        # Response format: {"status":1,"request":"TEXT"} 
                        if rj.get("status") == 1:
                            return rj.get("request")
                        else:
                            print(f"CaptchaAI Error: {rj.get('request')}")
                            return None
                    except:
                        # Fallback to plain text if not json
                        text = resp.text
                        if "|" in text:
                            status, ans = text.split("|", 1)
                            if status == "OK": return ans
                        return text
                else:
                    print(f"CaptchaAI HTTP Error: {resp.status_code}")
                    return None
                    
        except Exception as e:
            print(f"CaptchaAI Exception: {e}")
            return None

    def solve_grid(self, image_path, instructions="Select all images with..."):
        """
        Solves a grid captcha (e.g. Recaptcha V2 image challenge).
        Not fully implemented as standard endpoint requires specific parameters like 'recaptcha=1'.
        For now focusing on ImageToText as per likely use case replacing 'read text'.
        """
        pass
