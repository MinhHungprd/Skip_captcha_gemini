from flask import Flask, request, jsonify, send_file, make_response
import queue
import time
import mimetypes
import os
import io
from threading import Lock

app = Flask(__name__)

# Job queue to store prompts
job_queue = queue.Queue()
# Dictionary to store results: {job_id: result}
results = {}
results_lock = Lock()

# Store video data in memory
video_store = {}
video_store_lock = Lock()

# Simple job ID counter
job_counter = 0
job_counter_lock = Lock()

def get_next_job_id():
    global job_counter
    with job_counter_lock:
        job_counter += 1
        return str(job_counter)

def add_cors_headers(response):
    response.headers['Access-Control-Allow-Origin'] = '*'
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type'
    response.headers['Access-Control-Allow-Methods'] = 'POST, GET, OPTIONS'
    return response

@app.after_request
def after_request(response):
    return add_cors_headers(response)

@app.route('/chat', methods=['POST', 'OPTIONS'])
def chat():
    if request.method == 'OPTIONS':
        return jsonify({})

    data = request.json
    if not data or 'prompt' not in data:
        return jsonify({"error": "No prompt provided"}), 400

    prompt = data['prompt']
    video_path = data.get('video_path')
    
    job_id = get_next_job_id()
    job_payload = {
        "id": job_id,
        "prompt": prompt,
        "reuse": bool(data.get("reuse", False))
    }
    
    # Process video if provided
    if video_path:
        video_path = video_path.strip('"').strip("'")
        if os.path.exists(video_path):
            print(f"Processing video: {video_path}")
            mime_type, _ = mimetypes.guess_type(video_path)
            if not mime_type:
                mime_type = 'application/octet-stream'
            
            # Read file bytes
            with open(video_path, "rb") as f:
                video_bytes = f.read()
            
            with video_store_lock:
                video_store[job_id] = {
                    "data": video_bytes,
                    "mime": mime_type,
                    "filename": os.path.basename(video_path)
                }
            
            # Pass URL instead of data
            job_payload["video_url"] = f"http://localhost:5000/video/{job_id}"
            job_payload["video_filename"] = os.path.basename(video_path)
            job_payload["video_mime"] = mime_type
        else:
            print(f"Warning: Video file not found: {video_path}")
            return jsonify({"error": f"Video file not found: {video_path}"}), 400
    
    # Add job to queue
    job_queue.put(job_payload)
    print(f"Job {job_id} added to queue: {prompt[:30]}...")

    # Wait for result (polling)
    timeout = 300 
    start_time = time.time()
    
    while time.time() - start_time < timeout:
        with results_lock:
            if job_id in results:
                response_text = results.pop(job_id)
                with video_store_lock:
                    if job_id in video_store:
                        del video_store[job_id]
                return jsonify({"status": "success", "result": response_text})
        time.sleep(0.02)
        
    return jsonify({"error": "Timeout waiting for response"}), 504

@app.route('/get_job', methods=['GET'])
def get_job():
    try:
        job = job_queue.get_nowait()
        return jsonify(job)
    except queue.Empty:
        return jsonify({})

@app.route('/video/<job_id>', methods=['GET'])
def get_video(job_id):
    with video_store_lock:
        video_info = video_store.get(job_id)
    
    if not video_info:
        return "Video not found", 404
        
    response = make_response(send_file(
        io.BytesIO(video_info['data']),
        mimetype=video_info['mime'],
        as_attachment=True,
        download_name=video_info['filename']
    ))
    return response

@app.route('/submit_result', methods=['POST'])
def submit_result():
    data = request.json
    if not data or 'id' not in data or 'result' not in data:
        return jsonify({"error": "Invalid data"}), 400
        
    job_id = data['id']
    result = data['result']
    
    with results_lock:
        results[job_id] = result
        
    print(f"Result received for Job {job_id}")
    return jsonify({"status": "success"})

if __name__ == '__main__':
    print("Starting Gemini Automation Server on port 5000...")
    app.run(debug=True, port=5000)
