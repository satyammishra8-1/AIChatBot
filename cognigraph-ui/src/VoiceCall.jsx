import React, { useEffect, useRef, useState } from "react";

export default function VoiceCall({ apiBase = "http://127.0.0.1:8000", studentId, onTranscript, onClose }) {
  const [status, setStatus] = useState("Listening...");
  const [phase, setPhase] = useState("listening"); // "listening" | "thinking" | "speaking"
  const wsRef = useRef(null);
  const recognitionRef = useRef(null);
  const audioQueueRef = useRef([]);
  const currentAudioRef = useRef(null);
  const isPlayingRef = useRef(false);

  const stopAudioNow = () => {
    audioQueueRef.current = [];
    if (currentAudioRef.current) {
      currentAudioRef.current.pause();
      currentAudioRef.current = null;
    }
    isPlayingRef.current = false;
  };

  const playNext = () => {
    if (isPlayingRef.current || audioQueueRef.current.length === 0) return;
    isPlayingRef.current = true;
    setPhase("speaking");
    setStatus("Teacher speaking...");

    const url = audioQueueRef.current.shift();
    const audio = new Audio(url);
    currentAudioRef.current = audio;

    audio.onended = () => {
      URL.revokeObjectURL(url);
      isPlayingRef.current = false;
      if (audioQueueRef.current.length === 0) {
        setPhase("listening");
        setStatus("Listening...");
      }
      playNext();
    };
    audio.play().catch(() => {
      isPlayingRef.current = false;
      playNext();
    });
  };

  useEffect(() => {
    const wsUrl = `${apiBase.replace(/^http/, "ws")}/ws/voice-call`;
    const ws = new WebSocket(wsUrl);
    ws.binaryType = "blob";
    wsRef.current = ws;

    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRecognition) {
      alert("Please use Google Chrome or Microsoft Edge for live Voice Call.");
      onClose?.();
      return;
    }

    const recognition = new SpeechRecognition();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = "en-IN";
    recognitionRef.current = recognition;

    recognition.onspeechstart = () => {
      stopAudioNow();
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "interrupt" }));
      }
      setPhase("listening");
      setStatus("Listening...");
    };

    recognition.onresult = (event) => {
      const last = event.results[event.results.length - 1];
      if (last.isFinal) {
        const text = last[0].transcript.trim();
        if (text && ws.readyState === WebSocket.OPEN) {
          stopAudioNow();
          setPhase("thinking");
          setStatus("Thinking...");
          ws.send(JSON.stringify({ type: "speech", text, student_id: studentId }));
        }
      }
    };

    recognition.onend = () => {
      if (wsRef.current?.readyState === WebSocket.OPEN) {
        try { recognition.start(); } catch {}
      }
    };

    ws.onopen = () => {
      setPhase("listening");
      setStatus("Listening...");
      try { recognition.start(); } catch {}
    };

    ws.onmessage = (event) => {
      if (event.data instanceof Blob) {
        const url = URL.createObjectURL(event.data);
        audioQueueRef.current.push(url);
        playNext();
      } else {
        const msg = JSON.parse(event.data);
        if (msg.type === "final_transcript") {
          if (onTranscript && msg.transcript?.length) {
            onTranscript(msg.transcript);
          }
          stopAudioNow();
          recognition.onend = null;
          try { recognition.stop(); } catch {}
          ws.close();
          onClose?.();
        }
      }
    };

    return () => {
      stopAudioNow();
      recognition.onend = null;
      try { recognition.stop(); } catch {}
      if (ws.readyState === WebSocket.OPEN) ws.close();
    };
  }, [apiBase, studentId]);

  const handleEndCall = () => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "end_call" }));
    } else {
      onClose?.();
    }
  };

  const orbTheme = {
    listening: {
      gradient: "radial-gradient(circle at 35% 35%, #60a5fa, #2563eb 55%, #1e1b4b)",
      glow: "0 0 60px rgba(59, 130, 246, 0.75), 0 0 120px rgba(37, 99, 235, 0.45)",
      ring: "rgba(96, 165, 250, 0.35)",
      anim: "geminiBreathe 2.8s ease-in-out infinite",
    },
    thinking: {
      gradient: "radial-gradient(circle at 35% 35%, #c084fc, #7c3aed 55%, #1e1b4b)",
      glow: "0 0 70px rgba(168, 85, 247, 0.8), 0 0 130px rgba(124, 58, 237, 0.5)",
      ring: "rgba(192, 132, 252, 0.4)",
      anim: "geminiSpinPulse 1.4s ease-in-out infinite",
    },
    speaking: {
      gradient: "radial-gradient(circle at 35% 35%, #34d399, #06b6d4 50%, #3b82f6 85%)",
      glow: "0 0 80px rgba(52, 211, 153, 0.85), 0 0 150px rgba(6, 182, 212, 0.55)",
      ring: "rgba(52, 211, 153, 0.45)",
      anim: "geminiSpeakWave 0.9s ease-in-out infinite",
    },
  }[phase];

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Live Voice Teacher Call"
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 100,
        background: "radial-gradient(circle at center, rgba(15, 23, 42, 0.94) 0%, rgba(2, 6, 23, 0.98) 100%)",
        backdropFilter: "blur(14px)",
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "space-between",
        padding: "48px 24px",
        color: "#f8fafc",
      }}
    >
      <style>{`
        @keyframes geminiBreathe {
          0%, 100% { transform: scale(1); }
          50% { transform: scale(1.08); }
        }
        @keyframes geminiSpinPulse {
          0%, 100% { transform: scale(0.95) rotate(0deg); }
          50% { transform: scale(1.06) rotate(180deg); }
        }
        @keyframes geminiSpeakWave {
          0%, 100% { transform: scale(1.02); }
          50% { transform: scale(1.18); }
        }
        @keyframes geminiRipple {
          0% { transform: scale(0.95); opacity: 0.7; }
          100% { transform: scale(1.75); opacity: 0; }
        }
      `}</style>

      <div style={{ textAlign: "center" }}>
        <div style={{ fontSize: "12px", letterSpacing: "0.14em", textTransform: "uppercase", color: "#38bdf8", fontWeight: 700 }}>
          COGNIGRAPH-AI Live Voice Teacher
        </div>
        <div style={{ fontSize: "13px", color: "#94a3b8", marginTop: "4px" }}>
          VTU BCS515B • Speak naturally or interrupt anytime
        </div>
      </div>

      {/* Center Gemini-style Glowing Orb */}
      <div style={{ position: "relative", width: "220px", height: "220px", display: "grid", placeItems: "center" }}>
        <div
          style={{
            position: "absolute",
            width: "180px",
            height: "180px",
            borderRadius: "50%",
            border: `2px solid ${orbTheme.ring}`,
            animation: "geminiRipple 2.4s ease-out infinite",
          }}
        />
        <div
          style={{
            width: "156px",
            height: "156px",
            borderRadius: "50%",
            background: orbTheme.gradient,
            boxShadow: orbTheme.glow,
            animation: orbTheme.anim,
            transition: "background 400ms ease, box-shadow 400ms ease",
          }}
        />
      </div>

      <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: "20px" }}>
        <div style={{ fontSize: "18px", fontWeight: 600, letterSpacing: "0.02em", color: "#e2e8f0" }}>
          {status}
        </div>
        <button
          type="button"
          onClick={handleEndCall}
          style={{
            padding: "13px 28px",
            borderRadius: "999px",
            border: "1px solid rgba(248, 113, 113, 0.4)",
            background: "#dc2626",
            color: "#ffffff",
            fontSize: "15px",
            fontWeight: 700,
            cursor: "pointer",
            boxShadow: "0 10px 30px rgba(220, 38, 38, 0.4)",
          }}
        >
          End Call &amp; Sync Transcript
        </button>
      </div>
    </div>
  );
}