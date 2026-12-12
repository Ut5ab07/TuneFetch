document.addEventListener("DOMContentLoaded", () => {
    const API_BASE_URL = "https://tune-fetch-5ri1-sigma.vercel.app";

    function apiUrl(path) {
        return new URL(path, API_BASE_URL).toString();
    }

    const analyzeForm = document.getElementById("analyze-form");
    const processForm = document.getElementById("process-form");
    const urlInput = document.getElementById("youtube-url");
    const pasteBtn = document.getElementById("paste-btn");
    const analyzeBtn = document.getElementById("analyze-btn");
    const processBtn = document.getElementById("process-btn");

    const statusBox = document.getElementById("status-box");
    const statusText = document.getElementById("status-text");
    const errorBox = document.getElementById("error-box");
    const errorText = document.getElementById("error-text");

    const videoSection = document.getElementById("video-section");
    const thumbnailWrapper = document.getElementById("thumbnail-wrapper");
    const videoThumbnail = document.getElementById("video-thumbnail");
    const videoDuration = document.getElementById("video-duration");
    const videoTitle = document.getElementById("video-title");
    const videoChannel = document.getElementById("video-channel");
    const videoMeta = document.getElementById("video-meta");

    const formatSelect = document.getElementById("audio-format");
    const qualitySelect = document.getElementById("audio-quality");

    const downloadSection = document.getElementById("download-section");
    const successText = document.getElementById("success-text");
    const outputFilename = document.getElementById("output-filename");
    const singleOutputFilename = document.getElementById("single-output-filename");
    const playlistResults = document.getElementById("playlist-results");
    const playlistDownloadList = document.getElementById("playlist-download-list");
    const playlistFailures = document.getElementById("playlist-failures");
    const previewBox = document.querySelector(".preview-box");
    const singleDownloadActions = document.querySelector(".download-actions");
    const audioPreview = document.getElementById("audio-preview");
    const downloadBtn = document.getElementById("download-btn");

    let analyzedUrl = "";
    let analyzedIsPlaylist = false;
    let supportedQualities = ["128", "192", "256", "320"];
    let currentBlobUrl = null;

    function revokeCurrentBlob() {
        if (currentBlobUrl) {
            URL.revokeObjectURL(currentBlobUrl);
            currentBlobUrl = null;
        }
    }

    function showStatus(message) {
        errorBox.classList.add("hidden");
        statusText.textContent = message;
        statusBox.classList.remove("hidden");
    }

    function hideStatus() {
        statusBox.classList.add("hidden");
    }

    function showError(message) {
        hideStatus();
        errorText.textContent = message;
        errorBox.classList.remove("hidden");
    }

    function clearError() {
        errorBox.classList.add("hidden");
        errorText.textContent = "";
    }

    function setBusy(isBusy) {
        analyzeBtn.disabled = isBusy;
        pasteBtn.disabled = isBusy;
        urlInput.disabled = isBusy;
        processBtn.disabled = isBusy;
        formatSelect.disabled = isBusy;
        qualitySelect.disabled = isBusy || formatSelect.value === "wav";
    }

    function getHighestQuality() {
        return supportedQualities.reduce((best, current) => {
            return Number(current) > Number(best) ? current : best;
        }, supportedQualities[0] || "320");
    }

    function updateQualityOptions(preferHighest = false) {
        const selectedFormat = formatSelect.value;
        const previousQuality = qualitySelect.value;

        qualitySelect.innerHTML = "";

        if (selectedFormat === "wav") {
            const losslessOption = document.createElement("option");
            losslessOption.value = "lossless";
            losslessOption.textContent = "Lossless (PCM)";
            qualitySelect.appendChild(losslessOption);
            qualitySelect.disabled = true;
            return;
        }

        supportedQualities.forEach((kbps) => {
            const option = document.createElement("option");
            option.value = kbps;
            option.textContent = `${kbps} kbps`;
            qualitySelect.appendChild(option);
        });

        const highestQuality = getHighestQuality();
        if (!preferHighest && supportedQualities.includes(previousQuality)) {
            qualitySelect.value = previousQuality;
        } else {
            qualitySelect.value = highestQuality;
        }

        qualitySelect.disabled = false;
    }

    function triggerDownload(blobUrl, filename) {
        const tempLink = document.createElement("a");
        tempLink.href = blobUrl;
        tempLink.download = filename;
        tempLink.style.display = "none";
        document.body.appendChild(tempLink);
        tempLink.click();
        tempLink.remove();
    }

    async function processAudio() {
        if (!analyzedUrl) {
            showError("Please analyze a valid YouTube URL first.");
            return;
        }

        const format = formatSelect.value;
        const quality = format === "wav" ? "lossless" : qualitySelect.value;

        downloadSection.classList.add("hidden");
        audioPreview.removeAttribute("src");
        audioPreview.load();
        revokeCurrentBlob();
        playlistResults.classList.add("hidden");
        playlistDownloadList.replaceChildren();
        playlistFailures.replaceChildren();
        playlistFailures.classList.add("hidden");

        const qualityLabel = format === "wav" ? "Lossless" : `${quality} kbps`;
        showStatus(`Downloading and converting audio to ${format.toUpperCase()} (${qualityLabel})...`);

        const response = await fetch(apiUrl(analyzedIsPlaylist ? "/process-playlist" : "/process"), {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                url: analyzedUrl,
                format,
                quality,
            }),
        });

        const data = await response.json();
        if (!response.ok) {
            const failedTracks = (data.failed || [])
                .map((failure) => `${failure.title}: ${failure.error}`)
                .join("; ");
            throw new Error([data.error || "Audio processing failed.", failedTracks]
                .filter(Boolean)
                .join(" "));
        }

        if (analyzedIsPlaylist) {
            hideStatus();
            successText.textContent = `${data.message} Format: ${format.toUpperCase()} (${qualityLabel}).`;
            outputFilename.textContent = "Download tracks individually:";

            data.tracks.forEach((track) => {
                const item = document.createElement("li");
                const link = document.createElement("a");
                link.href = apiUrl(track.download_url);
                link.textContent = track.download_name;
                link.setAttribute("download", track.download_name);
                item.appendChild(link);
                playlistDownloadList.appendChild(item);
            });

            if (data.failed && data.failed.length > 0) {
                const heading = document.createElement("p");
                heading.textContent = `Skipped or unable to retrieve ${data.failed.length} track(s) or batch(es):`;
                playlistFailures.appendChild(heading);

                const failedList = document.createElement("ul");
                data.failed.forEach((failure) => {
                    const item = document.createElement("li");
                    item.textContent = `${failure.title}: ${failure.error}`;
                    failedList.appendChild(item);
                });
                playlistFailures.appendChild(failedList);
                playlistFailures.classList.remove("hidden");
            }

            previewBox.classList.add("hidden");
            singleDownloadActions.classList.add("hidden");
            playlistResults.classList.remove("hidden");
            downloadSection.classList.remove("hidden");
            return;
        }

        showStatus("Starting download...");
        const fileResponse = await fetch(apiUrl(data.download_url));
        if (!fileResponse.ok) {
            throw new Error("Failed to download the processed audio file.");
        }

        const audioBlob = await fileResponse.blob();
        currentBlobUrl = URL.createObjectURL(audioBlob);

        hideStatus();
        successText.textContent = `Audio ready (${format.toUpperCase()} · ${qualityLabel}). Download started automatically.`;
        singleOutputFilename.textContent = `File: ${data.download_name}`;

        audioPreview.src = currentBlobUrl;
        audioPreview.load();

        downloadBtn.href = currentBlobUrl;
        downloadBtn.setAttribute("download", data.download_name);

        previewBox.classList.remove("hidden");
        singleDownloadActions.classList.remove("hidden");
        downloadSection.classList.remove("hidden");
        triggerDownload(currentBlobUrl, data.download_name);
    }

    pasteBtn.addEventListener("click", async () => {
        clearError();
        if (!navigator.clipboard || !navigator.clipboard.readText) {
            showError("Clipboard access is unavailable in this browser. Please paste the URL manually.");
            urlInput.focus();
            return;
        }

        try {
            const text = await navigator.clipboard.readText();
            if (text && text.trim()) {
                urlInput.value = text.trim();
                urlInput.focus();
            } else {
                showError("Your clipboard is empty.");
            }
        } catch (err) {
            showError("Clipboard permission was denied. Please paste the URL manually.");
        }
    });

    formatSelect.addEventListener("change", () => updateQualityOptions(true));

    analyzeForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        clearError();

        const url = urlInput.value.trim();
        if (!url) {
            showError("Please enter a valid YouTube URL.");
            urlInput.focus();
            return;
        }

        videoSection.classList.add("hidden");
        downloadSection.classList.add("hidden");
        audioPreview.removeAttribute("src");
        audioPreview.load();
        revokeCurrentBlob();

        setBusy(true);
        showStatus("Validating URL and fetching video information...");

        try {
            const response = await fetch(apiUrl("/analyze"), {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ url }),
            });

            const data = await response.json();
            if (!response.ok) {
                throw new Error(data.error || "Unable to analyze this URL.");
            }

            analyzedUrl = data.normalized_url || url;
            analyzedIsPlaylist = data.type === "playlist";
            const playlistTrackCount = data.has_more_entries
                ? `${data.entry_count}+`
                : data.entry_count;
            thumbnailWrapper.classList.toggle("hidden", analyzedIsPlaylist);
            videoThumbnail.src = analyzedIsPlaylist ? "" : (data.thumbnail || "");
            videoThumbnail.alt = data.title ? `${data.title} thumbnail` : "Video thumbnail";
            videoDuration.textContent = analyzedIsPlaylist
                ? `${playlistTrackCount} tracks`
                : (data.duration_formatted || "0:00");
            videoTitle.textContent = data.title || "Untitled Video";
            videoChannel.textContent = data.channel ? `Channel: ${data.channel}` : "Channel: Unavailable";
            videoMeta.textContent = analyzedIsPlaylist
                ? `Playlist · all tracks will be processed in batches of up to ${data.playlist_batch_size}`
                : (data.duration_formatted ? `Duration: ${data.duration_formatted}` : "");
            processBtn.textContent = analyzedIsPlaylist ? "Process Playlist" : "Process Audio";

            if (Array.isArray(data.supported_qualities) && data.supported_qualities.length > 0) {
                supportedQualities = data.supported_qualities;
            } else {
                supportedQualities = ["128", "192", "256", "320"];
            }

            updateQualityOptions(true);
            videoSection.classList.remove("hidden");

            if (!analyzedIsPlaylist) {
                await processAudio();
            } else {
                hideStatus();
            }
        } catch (err) {
            showError(err.message || "Something went wrong while analyzing or downloading the audio.");
        } finally {
            setBusy(false);
        }
    });

    processForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        clearError();
        setBusy(true);

        try {
            await processAudio();
        } catch (err) {
            showError(err.message || "An error occurred while processing the audio.");
        } finally {
            setBusy(false);
        }
    });

    updateQualityOptions(true);
});
