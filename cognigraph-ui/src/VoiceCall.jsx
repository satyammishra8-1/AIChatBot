import { useEffect, useRef, useState } from "react";
import { PhoneOff } from "lucide-react";

export default function VoiceCall({ apiBase, studentId, onTranscript, onClose }) {
  const [status, setStatus] = useState("Connecting…");
  const socketRef = useRef(null);
  const recognitionRef = useRef(null);
  const audioRef = useRef(null);
  const audioQueueRef = useRef([]);
  const currentAudioUrlRef = useRef(null);
  const openRef = useRef(true);
  const pendingEndRef = useRef(false);
  const transcriptCallbackRef = useRef(onTranscript);
  const closeCallbackRef = useRef(onClose);

  transcriptCallbackRef.current = onTranscript;
  closeCallbackRef.current = onClose;

  const clearPlayback = () => {
    audioQueueRef.current = [];
    const audio = audioRef.current;
    if (audio) {
      audio.pause();
      audio.currentTime = 0;
      audio.removeAttribute("src");
      audio.load();
    }
    if (currentAudioUrlRef.current) {
      URL.revokeObjectURL(currentAudioUrlRef.current);
      currentAudioUrlRef.current = null;
    }
  };

  const playNextAudio = () => {
    if (!openRef.current || currentAudioUrlRef.current || !audioQueueRef.current.length) return;
    const audio = audioRef.current;
    if (!audio) return;
    const wav = audioQueueRef.current.shift();
    const url = URL.createObjectURL(wav);
    currentAudioUrlRef.current = url;
    audio.src = url;
    audio.onended = () => {
      URL.revokeObjectURL(url);
      currentAudioUrlRef.current = null;
      playNextAudio();
    };
    audio.onerror = () => {
      URL.revokeObjectURL(url);
      currentAudioUrlRef.current = null;
      playNextAudio();
    };
    audio.play().catch(() => {
      URL.revokeObjectURL(url);
      currentAudioUrlRef.current = null;
      setStatus("Tap the screen or check audio permissions to hear the teacher.");
    });
  };

  const startRecognition = (socket) => {
    const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!Recognition) {
      setStatus("Speech recognition is not available in this browser.");
      return;
    }
    const recognition = new Recognition();
    recognition.lang = "en-IN";
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.onspeechstart = () => {
      clearPlayback();
      if (socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({ type: "interrupt" }));
      }
      setStatus("Listening");
    };
    recognition.onresult = (event) => {
      for (let index = event.resultIndex; index < event.results.length; index += 1) {
        const result = event.results[index];
        const text = result[0]?.transcript?.trim();
        if (result.isFinal && text && socket.readyState === WebSocket.OPEN) {
          socket.send(JSON.stringify({ type: "speech", text }));
          setStatus("Thinking");
        }
      }
    };
    recognition.onerror = (event) => {
      if (event.error === "not-allowed" || event.error === "service-not-allowed") {
        setStatus("Microphone permission is required for a voice call.");
        openRef.current = false;
      }
    };
    recognition.onend = () => {
      if (openRef.current && socket.readyState === WebSocket.OPEN) {
        window.setTimeout(() => {
          if (openRef.current && socket.readyState === WebSocket.OPEN) {
            try { recognition.start(); } catch { /* recognition may still be restarting */ }
          }
        }, 250);
      }
    };
    recognitionRef.current = recognition;
    try {
      recognition.start();
    } catch {
      setStatus("Could not start speech recognition.");
    }
  };

  useEffect(() => {
    openRef.current = true;
    const wsBase = apiBase.replace(/^http/, "ws");
    const socket = new WebSocket(`${wsBase}/ws/voice-call`);
    socket.binaryType = "arraybuffer";
    socketRef.current = socket;
    audioRef.current = new Audio();

    socket.onopen = () => {
      socket.send(JSON.stringify({ type: "start", student_id: studentId }));
      if (pendingEndRef.current) {
        socket.send(JSON.stringify({ type: "end_call" }));
        return;
      }
      setStatus("Listening");
      startRecognition(socket);
    };
    socket.onmessage = (event) => {
      if (typeof event.data !== "string") {
        audioQueueRef.current.push(new Blob([event.data], { type: "audio/wav" }));
        playNextAudio();
        return;
      }
      let message;
      try {
        message = JSON.parse(event.data);
      } catch {
        return;
      }
      if (message.type === "ready") setStatus("Listening");
      if (message.type === "thinking") setStatus("Thinking");
      if (message.type === "sentence") setStatus("Speaking");
      if (message.type === "audio_error") setStatus("Teacher audio is unavailable; continuing the call.");
      if (message.type === "error") setStatus(message.detail || "Voice call error.");
      if (message.type === "interrupted") setStatus("Listening");
      if (message.type === "end_call") {
        transcriptCallbackRef.current?.(message.final_transcript || []);
        closeCallbackRef.current?.();
      }
    };
    socket.onerror = () => setStatus("Could not connect to the voice teacher.");
    socket.onclose = () => closeCallbackRef.current?.();

    return () => {
      openRef.current = false;
      recognitionRef.current?.stop();
      clearPlayback();
      if (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING) {
        socket.close();
      }
    };
  }, [apiBase, studentId]);

  const endCall = () => {
    openRef.current = false;
    recognitionRef.current?.stop();
    clearPlayback();
    const socket = socketRef.current;
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: "end_call" }));
      setStatus("Ending call");
    } else if (socket?.readyState === WebSocket.CONNECTING) {
      pendingEndRef.current = true;
      setStatus("Ending call");
    } else {
      closeCallbackRef.current?.();
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Voice Teacher phone call"
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 100,
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        gap: 24,
        background: "rgba(2, 6, 23, 0.97)",
        color: "#f8fafc",
      }}
    >
      <div
        aria-hidden="true"
        style={{
          width: 150,
          height: 150,
          borderRadius: "50%",
          background: "radial-gradient(circle at 35% 30%, #67e8f9, #2563eb 55%, #172554)",
          boxShadow: "0 0 70px rgba(56, 189, 248, 0.3)",
          animation: "voice-orb-pulse 1.8s ease-in-out infinite",
        }}
      />
      <div role="status" aria-live="polite" style={{ color: "#cbd5e1", fontSize: 16 }}>
        {status}
      </div>
      <button
        type="button"
        onClick={endCall}
        aria-label="End call"
        style={{
          display: "flex",
          alignItems: "center",
          gap: 8,
          padding: "12px 20px",
          border: 0,
          borderRadius: 999,
          background: "#dc2626",
          color: "#fff",
          cursor: "pointer",
          fontWeight: 700,
        }}
      >
        <PhoneOff size={18} /> End Call
      </button>
    </div>
  );
}
