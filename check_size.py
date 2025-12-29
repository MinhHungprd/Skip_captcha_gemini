
import struct

def get_image_size(file_path):
    with open(file_path, 'rb') as f:
        data = f.read()
        
    # Standard JPEG marker implementation (simplified)
    # This is a fallback if cv2 is acting up or silent
    try:
        import PIL.Image
        img = PIL.Image.open(file_path)
        print(f"PIL Size: {img.size}")
        return
    except ImportError:
        pass
        
    try:
        import cv2
        img = cv2.imread(file_path)
        if img is not None:
            print(f"CV2 Shape: {img.shape}")
            return
        else:
            print("CV2 failed to load image")
    except ImportError:
        print("CV2 not installed")

if __name__ == "__main__":
    get_image_size('pic/1.jpg')
