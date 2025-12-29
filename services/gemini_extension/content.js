// Content script for Gemini Automation

const CONFIG = {
    checkInterval: 150, // Optimized: 150ms
    selectors: {
        newChat: "//button[@aria-label='Cuộc trò chuyện mới']",
        input: "//div[@aria-label='Nhập câu lệnh tại đây']",
        send: "//button[@aria-label='Gửi tin nhắn']",
        stopGenerating: "//button[contains(@aria-label, 'Ngừng tạo câu trả lời')]",
    }
};

const statusPanel = document.createElement('div');
statusPanel.style.position = 'fixed';
statusPanel.style.top = '10px';
statusPanel.style.right = '10px';
statusPanel.style.background = 'rgba(0, 0, 0, 0.8)';
statusPanel.style.color = '#fff';
statusPanel.style.padding = '10px';
statusPanel.style.borderRadius = '5px';
statusPanel.style.zIndex = '9999';
statusPanel.style.fontSize = '12px';
statusPanel.style.fontFamily = 'monospace';
statusPanel.innerText = 'Gemini Bot: Initializing...';
document.body.appendChild(statusPanel);

function updateStatus(text, color = 'white') {
    statusPanel.innerText = `Bot: ${text}`;
    statusPanel.style.color = color;
}

function getElementByXpath(path) {
    return document.evaluate(path, document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue;
}

function getAllElementsByXpath(path) {
    const snapshots = document.evaluate(path, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
    const results = [];
    for (let i = 0; i < snapshots.snapshotLength; i++) {
        results.push(snapshots.snapshotItem(i));
    }
    return results;
}

function sleep(ms) {
    return new Promise(resolve => setTimeout(resolve, ms));
}

let isProcessing = false;
let isContextInvalidated = false;

async function checkJob() {
    if (isProcessing || isContextInvalidated) return;

    try {
        chrome.runtime.sendMessage({ action: 'check_job' }, async (response) => {
            if (chrome.runtime.lastError) {
                const msg = chrome.runtime.lastError.message;
                if (msg.includes("Extension context invalidated")) {
                    isContextInvalidated = true;
                    updateStatus("EXTENSION UPDATED - PLEASE REFRESH PAGE", "red");
                }
                return;
            }

            if (response && response.job && response.job.prompt) {
                console.log('Received job ID:', response.job.id);
                updateStatus(`Got Job: ${response.job.id}`, "yellow");
                isProcessing = true;
                try {
                    await processJob(response.job);
                    updateStatus("Job Done - Idle", "#0f0");
                } catch (e) {
                    console.error("Job failed", e);
                    updateStatus(`Failed: ${e.message.slice(0, 20)}...`, "red");
                } finally {
                    isProcessing = false;
                }
            } else {
                if (statusPanel.innerText.includes("Initializing")) updateStatus("Connected - Idle", "#0f0");
            }
        });
    } catch (e) {
        if (e.message.includes("Extension context invalidated")) {
            isContextInvalidated = true;
            updateStatus("PLEASE REFRESH PAGE", "red");
        }
    }
}

function verifyUploadStarted() {
    const uploading = document.body.innerText.includes("Đang tải lên") || document.querySelector('.uploading');
    const chip = document.querySelector("mat-chip-row, [data-test-id='file-chip']");
    const progressBar = document.querySelector('mat-progress-bar, [role="progressbar"]');
    return !!(uploading || chip || progressBar);
}

// --- PASTE STRATEGY ---
async function triggerUpload(videoUrl, filename, mimeType) {
    updateStatus("Fetching video...", "yellow");
    let blob;
    try {
        const resp = await fetch(videoUrl);
        if (!resp.ok) throw new Error("Fetch failed: " + resp.status);
        blob = await resp.blob();
    } catch (e) {
        throw new Error("Download video failed: " + e.message);
    }

    const file = new File([blob], filename, { type: mimeType });

    // PASTE EVENT STRATEGY
    updateStatus("Simulating Paste...", "yellow");

    const inputArea = getElementByXpath(CONFIG.selectors.input);
    const contentEditable = document.querySelector("div[contenteditable]");
    const target = contentEditable || inputArea || document.body;

    target.focus();
    await sleep(50); // Optimized from 500ms

    const dataTransfer = new DataTransfer();
    dataTransfer.items.add(file);

    const pasteEvent = new ClipboardEvent('paste', {
        bubbles: true,
        cancelable: true,
        clipboardData: dataTransfer
    });

    target.dispatchEvent(pasteEvent);

    // Optimized: Check for upload start dynamically instead of waiting 1000ms
    let started = false;
    for (let i = 0; i < 20; i++) { // Max 1s
        if (verifyUploadStarted()) {
            started = true;
            break;
        }
        if (verifyUploadStarted()) {
            started = true;
            break;
        }
        await sleep(50);
    }

    // Verify it caught on
    if (!started) {
        const hiddenInput = document.querySelector("input[type='file']");
        if (hiddenInput) {
            updateStatus("Found Hidden Input, attempting assign...", "yellow");
            hiddenInput.files = dataTransfer.files;
            hiddenInput.dispatchEvent(new Event('change', { bubbles: true }));
        } else {
            // Try one more paste on document body as backup
            document.body.dispatchEvent(pasteEvent);
            await sleep(200);
            if (!verifyUploadStarted()) {
                updateStatus("Paste failed, no hidden input found", "red");
                throw new Error("Upload failed to start.");
            }
        }
    }

    updateStatus("Upload Started...", "yellow");
}

async function typePrompt(text) {
    updateStatus("Typing prompt...", "yellow");
    const inputBox = await waitForElement(CONFIG.selectors.input);
    if (!inputBox) throw new Error("Input box not found");

    // Explicitly re-focus
    inputBox.focus();
    inputBox.click();
    await sleep(500);

    // Attempt 1: execCommand
    document.execCommand('insertText', false, text);
    await sleep(100);

    // Check if empty (or only contains chip)
    // Note: InnerText might contain the filename of the chip, so be careful.
    if (!inputBox.innerText.includes(text.substring(0, 10))) {
        console.log("execCommand failed, trying manual insertion");
        updateStatus("Retry typing...", "orange");

        const evt = new InputEvent('textInput', {
            bubbles: true,
            cancelable: true,
            data: text,
            inputType: 'insertText'
        });
        inputBox.dispatchEvent(evt);

        if (!inputBox.innerText.includes(text.substring(0, 10))) {
            // Fallback: appendTextNode
            inputBox.appendChild(document.createTextNode(text));
            inputBox.dispatchEvent(new Event('input', { bubbles: true }));
        }
    }
}

async function processJob(job) {
    console.log("Starting job processing...");

    const newChatBtn = getElementByXpath(CONFIG.selectors.newChat);
    if (newChatBtn && !job.reuse) {
        updateStatus("Clicking New Chat", "yellow");
        newChatBtn.click();
        await sleep(2000);
    } else {
        updateStatus("Reusing Chat...", "green");
    }

    // 1. START UPLOAD
    if (job.video_url) {
        await triggerUpload(job.video_url, job.video_filename, job.video_mime);
        // Do NOT wait for completion here, just wait a sec for UI to stabilize
        await sleep(200);
    }

    // 2. TYPE PROMPT IMMEDIATELY
    await typePrompt(job.prompt);
    await sleep(100);

    // 3. WAIT FOR SEND ENABLED
    updateStatus("Waiting for Send button...", "yellow");
    const sendBtn = await waitForElement(CONFIG.selectors.send);
    if (sendBtn) {
        const startWait = Date.now();
        // Wait while disabled OR while upload indicators are present (double check)
        // Usually Enabled implies upload done, but let's be safe.
        while (sendBtn.disabled || sendBtn.getAttribute("aria-disabled") === "true") {

            // Visual feedback
            const percent = document.querySelector('mat-progress-bar')?.getAttribute('aria-valuenow');
            if (percent) updateStatus(`Uploading: ${Math.round(percent)}%`, "orange");
            else updateStatus("Waiting for Send Enabled...", "orange");

            if (Date.now() - startWait > 600000) { // 10 mins max
                updateStatus("Send button Stuck!", "red");
                throw new Error("Send button remained disabled for too long");
            }
            await sleep(50);
        }

        updateStatus("Sending...", "yellow");
        sendBtn.click();
    } else {
        throw new Error("Send button not found");
    }

    await waitForDisappear(CONFIG.selectors.stopGenerating);
    await sleep(50);

    updateStatus("Extracting result...", "yellow");
    const responseText = getLatestResponse();
    console.log("Got response:", responseText);

    updateStatus("Sending back to server...", "yellow");
    chrome.runtime.sendMessage({
        action: 'submit_result',
        jobId: job.id,
        result: responseText
    });
}

// ... Helpers ...

async function waitForElement(xpath, timeout = 10000) {
    const start = Date.now();
    while (Date.now() - start < timeout) {
        const el = getElementByXpath(xpath);
        if (el) return el;
        await sleep(100); // Optimized: 100ms
    }
    return null;
}

async function waitForDisappear(xpath, timeout = 300000) {
    const start = Date.now();
    let appeared = false;
    updateStatus("Waiting for response...", "yellow");

    for (let i = 0; i < 30; i++) {
        if (getElementByXpath(xpath)) {
            appeared = true;
            break;
        }
        await sleep(500);
    }

    if (!appeared) console.log("Warning: Stop button never appeared");

    while (Date.now() - start < timeout) {
        if (getElementByXpath(xpath) === null) return true;
        await sleep(50); // Optimized: 50ms
    }
    return false;
}

function getLatestResponse() {
    const markdownDivs = document.querySelectorAll('.markdown');
    if (markdownDivs.length > 0) {
        return markdownDivs[markdownDivs.length - 1].innerText;
    }
    const copyBtns = getAllElementsByXpath("//button[@aria-label='Sao chép']");
    if (copyBtns.length > 0) {
        const btn = copyBtns[copyBtns.length - 1];
        let p = btn.parentElement;
        for (let i = 0; i < 6; i++) {
            if (p) {
                const text = p.innerText;
                if (text.length > 50 && !text.includes("Sao chép")) {
                    return text;
                }
                p = p.parentElement;
            }
        }
    }
    return "Error: Could not extract text";
}

setInterval(checkJob, CONFIG.checkInterval);
