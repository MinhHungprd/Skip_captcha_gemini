import requests
import json
import os

# Configuration
SERVER_URL = "http://127.0.0.1:5000/chat"
INPUT_FILE = r"D:\MMO\edit_video\edit_video_tiktok\prompt\voice.txt"
OUTPUT_FILE = "response.txt"
INPUT_VIDEO = r"D:\MMO\edit_video\edit_video_tiktok\outputs\02_H002_Bí Ẩn Đầm Lầy Đen & Ếch Khổng Lồ.mp4" # Nhập đường dẫn video vào đây nếu muốn hardcode (VD: r"D:\video.mp4")

def read_prompt():
    if os.path.exists(INPUT_FILE):
        with open(INPUT_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    return "Viết một đoạn văn ngắn về AI"

def save_response(text):
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"Saved response to {OUTPUT_FILE}")

def main():
    prompt = read_prompt()
    print(f"Sending prompt: {prompt[:50]}...")
    
    # Optional video path
    video_path = None
    
    # Check Config first
    if INPUT_VIDEO and os.path.exists(INPUT_VIDEO.strip('"').strip("'")):
         video_path = INPUT_VIDEO.strip('"').strip("'")
         print(f"Using video from config: {video_path}")
    else:
        # Check if user wants to send a video interactively
        input_video = input("Enter path to video file (or press Enter to skip): ").strip()
        if input_video:
            # Remove quotes if user dragged and dropped file
            input_video = input_video.strip('"').strip("'")
            if os.path.exists(input_video):
                video_path = input_video
            else:
                print(f"Warning: File not found: {input_video}")
    
    payload = {"prompt": prompt}
    if video_path:
        payload["video_path"] = video_path

    headers = {"Content-Type": "application/json"}

    try:
        print("Uploading & waiting for Gemini...")
        response = requests.post(SERVER_URL, json=payload, headers=headers)
        
        if response.status_code == 200:
            data = response.json()
            if "result" in data:
                result_text = data["result"]
                print("\n=== Gemini Response ===")
                print(result_text)
                print("=======================")
                save_response(result_text)
            else:
                print("Response format warning:", data)
        else:
            print(f"Error {response.status_code}: {response.text}")

    except Exception as e:
        print(f"Connection failed: {e}")

if __name__ == "__main__":
    main()
