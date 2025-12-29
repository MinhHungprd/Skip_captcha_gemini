import cv2
import json
import os
import numpy as np

# --- HÀM VẼ ĐƯỜNG CONG (MÔ PHỎNG NGÓN CÁI) ---
def calculate_bezier_point(t, p0, p1, p2):
    """Tính toán điểm trên đường cong Bezier bậc 2"""
    return (1-t)**2 * p0 + 2 * (1-t) * t * p1 + t**2 * p2

def draw_thumb_swipe(img, start, end, color):
    """Vẽ đường vuốt cong mô phỏng ngón cái tay phải"""
    sx, sy = start
    ex, ey = end
    
    # Tạo điểm điều khiển (Control Point) lệch về phía góc dưới phải
    # giúp đường vuốt cong tự nhiên theo khớp ngón cái
    mid_x = (sx + ex) / 2
    mid_y = (sy + ey) / 2
    
    # Độ cong: Lệch 20% so với đường thẳng
    control_x = mid_x + abs(ex - sx) * 0.2  
    control_y = mid_y + abs(ey - sy) * 0.2

    # Vẽ đường cong bằng tập hợp các đoạn thẳng nhỏ
    points = []
    for t in np.linspace(0, 1, 20): # Chia làm 20 đoạn nhỏ
        px = calculate_bezier_point(t, sx, control_x, ex)
        py = calculate_bezier_point(t, sy, control_y, ey)
        points.append((int(px), int(py)))
    
    # Vẽ nối các điểm
    for j in range(len(points) - 1):
        cv2.line(img, points[j], points[j+1], color, 4, cv2.LINE_AA)
        
    # Vẽ mũi tên ở cuối
    cv2.circle(img, (int(ex), int(ey)), 10, color, -1, cv2.LINE_AA)

# --- HÀM CHÍNH ---
def draw_actions(image_path, json_path, output_path):
    # 1. Kiểm tra file tồn tại
    if not os.path.exists(image_path):
        print(f"Lỗi: Không tìm thấy file ảnh tại {image_path}")
        return
    if not os.path.exists(json_path):
        print(f"Lỗi: Không tìm thấy file JSON tại {json_path}")
        return

    # 2. Đọc ảnh
    img = cv2.imread(image_path)
    if img is None:
        print("Lỗi: Không thể đọc file ảnh.")
        return

    # Lấy kích thước thực tế
    h, w = img.shape[:2]
    print(f"Kích thước ảnh: {w}x{h}")

    # 3. Đọc JSON
    try:
        with open(json_path, 'r', encoding='utf-8') as f:
            actions = json.load(f)
    except Exception as e:
        print(f"Lỗi đọc JSON: {e}")
        return

    # Cấu hình màu (BGR)
    color_tap = (0, 0, 255)      # Đỏ (Tap)
    color_swipe = (255, 100, 0)  # Xanh cam (Swipe)
    color_input = (0, 255, 255)  # Vàng (Input Text)
    text_color = (255, 255, 255) # Trắng

    print("--- Bắt đầu vẽ hành động Mobile ---")

    for i, action in enumerate(actions):
        act_type = action.get("action")

        # --- XỬ LÝ TAP (CHẠM) ---
        if act_type == "tap":
            # Lấy toạ độ (Ưu tiên norm_x/y chuẩn hoá 0-1000)
            if "norm_x" in action:
                cx = int((action["norm_x"] / 1000) * w)
                cy = int((action["norm_y"] / 1000) * h)
            else:
                cx = action.get("x", 0)
                cy = action.get("y", 0)

            # Vẽ Tap
            cv2.circle(img, (cx, cy), 15, color_tap, -1, cv2.LINE_AA)
            cv2.circle(img, (cx, cy), 15, (255, 255, 255), 2, cv2.LINE_AA)
            
            # Label
            label = f"{i+1}"
            cv2.putText(img, label, (cx - 5, cy + 5), 
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, text_color, 2)
            
            print(f"Step {i+1}: Tap tại ({cx}, {cy})")

        # --- XỬ LÝ SWIPE (VUỐT CONG) ---
        elif act_type == "swipe":
            # Tính toán điểm đầu/cuối
            if "start_x" in action: 
                sx = int((action["start_x"] / 1000) * w)
                sy = int((action["start_y"] / 1000) * h)
                ex = int((action["end_x"] / 1000) * w)
                ey = int((action["end_y"] / 1000) * h)

            # Gọi hàm vẽ đường cong thay vì đường thẳng
            draw_thumb_swipe(img, (sx, sy), (ex, ey), color_swipe)
            
            # Ghi chú "Swipe"
            mid_x = int((sx + ex) / 2)
            mid_y = int((sy + ey) / 2)
            cv2.putText(img, f"Swipe {i+1}", (mid_x, mid_y), 
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, text_color, 2, cv2.LINE_AA)

            print(f"Step {i+1}: Swipe cong từ ({sx}, {sy}) đến ({ex}, {ey})")

        # --- XỬ LÝ INPUT TEXT (NHẬP LIỆU) ---
        elif act_type == "input_text":
            text_content = action.get("text", "")
            
            # Vẽ khung hiển thị text ở phía dưới màn hình (dạng Subtitle/Toast)
            font_scale = 1
            thickness = 2
            font = cv2.FONT_HERSHEY_SIMPLEX
            
            display_text = f"Typing: '{text_content}'"
            (text_w, text_h), _ = cv2.getTextSize(display_text, font, font_scale, thickness)
            
            # Vị trí đặt text (Giữa màn hình, gần đáy)
            text_x = (w - text_w) // 2
            text_y = h - 100 
            
            # Vẽ hộp nền đen để dễ đọc
            padding = 10
            cv2.rectangle(img, 
                          (text_x - padding, text_y - text_h - padding), 
                          (text_x + text_w + padding, text_y + padding), 
                          (0, 0, 0), -1)
            
            # Vẽ chữ màu vàng
            cv2.putText(img, display_text, (text_x, text_y), 
                        font, font_scale, color_input, thickness, cv2.LINE_AA)
            
            print(f"Step {i+1}: Nhập văn bản '{text_content}'")

    # 4. Lưu và hiển thị
    cv2.imwrite(output_path, img)
    print(f"Đã lưu ảnh kết quả: {output_path}")

    # Resize để hiển thị
    display_h, display_w = img.shape[:2]
    max_h = 800
    if display_h > max_h:
        scale = max_h / display_h
        img_display = cv2.resize(img, None, fx=scale, fy=scale)
        cv2.imshow("Result Visualization", img_display)
    else:
        cv2.imshow("Result Visualization", img)

    cv2.waitKey(0)
    cv2.destroyAllWindows()

# --- CHẠY THỬ ---
# Thay đổi tên file cho phù hợp
draw_actions('pic/5.jpg', 'actions.json', 'result_action.jpg')