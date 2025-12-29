// Background service worker

// Function to fetch job from server
async function fetchJob() {
    try {
        const response = await fetch('http://localhost:5000/get_job');
        if (response.ok) {
            const data = await response.json();
            return data; // Returns job object or empty object
        }
    } catch (error) {
        console.error('Error fetching job:', error);
    }
    return null;
}

// Function to submit result to server
async function submitResult(jobId, result) {
    try {
        const response = await fetch('http://localhost:5000/submit_result', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({ id: jobId, result: result })
        });
        return response.ok;
    } catch (error) {
        console.error('Error submitting result:', error);
        return false;
    }
}

// Listen for messages from content script
chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
    if (request.action === 'check_job') {
        fetchJob().then(job => {
            sendResponse({ job: job });
        });
        return true; // Will respond asynchronously
    } else if (request.action === 'submit_result') {
        submitResult(request.jobId, request.result).then(success => {
            sendResponse({ success: success });
        });
        return true;
    }
});
