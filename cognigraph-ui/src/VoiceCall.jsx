import React, { useEffect, useRef, useState } from "react";

export default function VoiceCall({ apiBase = "http://127.0.0.1:8000", studentId, onTranscript, onClose }) {
  const [status, setStatus] = useState("Connecting...");
  const [phase, setPhase] = useState("listening"); // "listening" | "hearing" | "thinking" | "speaking"

  const wsRef = useRef(null);
  const recognitionRef = useRef(null);
  const audioQueueRef = useRef([]);
  const currentAudioRef = useRef(null);
  const isPlayingRef = useRef(false);
  const isSpeakingTtsRef = useRef(false);
  const callActiveRef = useRef(true);
  const speechBufferRef = useRef("");
  const sendTimerRef = useRef(null);

  const resumeMicAfterSpeech = () => {
    if (!callActiveRef.current) return;
    setPhase("listening");
    setStatus("Mic ready — Speak now...");
    try {
      recognitionRef.current?.start();
    } catch {}
  };

  const pauseMicDuringSpeech = () => {
    try {
      recognitionRef.current?.stop();
    } catch {}
  };

  const stopAudioNow = () => {
    window.speechSynthesis?.cancel();
    isSpeakingTtsRef.current = false;
    audioQueueRef.current.forEach((url) => URL.revokeObjectURL(url));
    audioQueueRef.current = [];
    if (currentAudioRef.current) {
      currentAudioRef.current.pause();
      currentAudioRef.current.removeAttribute("src");
      currentAudioRef.current.load();
      currentAudioRef.current = null;
    }
    isPlayingRef.current = false;
  };

  const speakTextNow = (rawText) => {
    const clean = (rawText || "").replace(/[*`#_-]/g, "").trim();
    if (!clean) return;

    stopAudioNow();
    pauseMicDuringSpeech();
    setPhase("speaking");
    setStatus("Teacher speaking...");

    if (!window.speechSynthesis) {
      resumeMicAfterSpeech();
      return;
    }

    isSpeakingTtsRef.current = true;
    const utter = new SpeechSynthesisUtterance(clean);
    const voices = window.speechSynthesis.getVoices();
    const preferred =
      voices.find((v) => v.lang.includes("en-IN") && v.name.includes("Natural")) ||
      voices.find((v) => v.lang.includes("en-IN")) ||
      voices.find((v) => v.lang.startsWith("en"));
    if (preferred) utter.voice = preferred;
    utter.rate = 0.98;
    utter.pitch = 1.0;

    utter.onend = () => {
      isSpeakingTtsRef.current = false;
      resumeMicAfterSpeech();
    };
    utter.onerror = () => {
      isSpeakingTtsRef.current = false;
      resumeMicAfterSpeech();
    };

    window.speechSynthesis.speak(utter);
  };

  const playNext = () => {
    if (isPlayingRef.current || audioQueueRef.current.length === 0) return;
    isPlayingRef.current = true;
    pauseMicDuringSpeech();
    setPhase("speaking");
    setStatus("Teacher speaking...");

    const url = audioQueueRef.current.shift();
    const audio = new Audio(url);
    currentAudioRef.current = audio;

    audio.onended = () => {
      URL.revokeObjectURL(url);
      currentAudioRef.current = null;
      isPlayingRef.current = false;
      if (audioQueueRef.current.length === 0) {
        resumeMicAfterSpeech();
      } else {
        playNext();
      }
    };
    audio.onerror = () => {
      URL.revokeObjectURL(url);
      currentAudioRef.current = null;
      isPlayingRef.current = false;
      resumeMicAfterSpeech();
    };
    audio.play().catch(() => {
      URL.revokeObjectURL(url);
      currentAudioRef.current = null;
      isPlayingRef.current = false;
      resumeMicAfterSpeech();
    });
  };

  useEffect(() => {
    window.speechSynthesis?.getVoices();
  }, []);

  useEffect(() => {
    callActiveRef.current = true;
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
    recognition.maxAlternatives = 1;
    recognition.lang = "en-IN";
    recognitionRef.current = recognition;

    recognition.onsoundstart = () => {
      if (!isPlayingRef.current && !isSpeakingTtsRef.current) {
        setPhase("hearing");
        setStatus("Hearing your voice...");
      }
    };

    recognition.onspeechstart = () => {
      if (!isPlayingRef.current && !isSpeakingTtsRef.current) {
        setPhase("hearing");
        setStatus("Hearing your voice...");
      }
    };

    recognition.onresult = (event) => {
      if (isPlayingRef.current || isSpeakingTtsRef.current) return;

      const last = event.results[event.results.length - 1];
      const text = last[0].transcript.trim();
      if (!text) return;

      if (!last.isFinal) {
        setPhase("hearing");
        setStatus(`Hearing: "${text}..."`);
        return;
      }

      speechBufferRef.current = `${speechBufferRef.current} ${text}`.trim();
      clearTimeout(sendTimerRef.current);
      sendTimerRef.current = setTimeout(() => {
        const finalUtterance = speechBufferRef.current;
        speechBufferRef.current = "";
        if (finalUtterance && ws.readyState === WebSocket.OPEN) {
          pauseMicDuringSpeech();
          setPhase("thinking");
          setStatus("Thinking...");
          ws.send(JSON.stringify({ type: "speech", text: finalUtterance, student_id: studentId }));
        }
      }, 650);
    };

    recognition.onend = () => {
      if (
        callActiveRef.current &&
        wsRef.current?.readyState === WebSocket.OPEN &&
        !isPlayingRef.current &&
        !isSpeakingTtsRef.current
      ) {
        try {
          recognition.start();
        } catch {}
      }
    };

    ws.onopen = () => {
      setPhase("listening");
      setStatus("Mic ready — Speak now...");
      try {
        recognition.start();
      } catch {}
    };

    ws.onmessage = (event) => {
      if (event.data instanceof Blob) {
        const url = URL.createObjectURL(event.data);
        audioQueueRef.current.push(url);
        playNext();
      } else {
        const msg = JSON.parse(event.data);
        if (msg.type === "final_transcript") {
          callActiveRef.current = false;
          if (onTranscript && msg.transcript?.length) {
            onTranscript(msg.transcript);
          }
          stopAudioNow();
          recognition.onend = null;
          try {
            recognition.stop();
          } catch {}
          ws.close();
          onClose?.();
        } else {
          const spokenReply = msg.reply || msg.text || msg.message || msg.content;
          if (spokenReply) {
            speakTextNow(spokenReply);
          }
        }
      }
    };

    return () => {
      callActiveRef.current = false;
      clearTimeout(sendTimerRef.current);
      stopAudioNow();
      recognition.onend = null;
      try {
        recognition.stop();
      } catch {}
      if (ws.readyState === WebSocket.OPEN) ws.close();
    };
  }, [apiBase, studentId]);

  const handleEndCall = () => {
    callActiveRef.current = false;
    clearTimeout(sendTimerRef.current);
    stopAudioNow();
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "end_call" }));
    } else {
      onClose?.();
    }
  };

  const orbTheme = {
    listening: {
      gradient: "radial-gradient(circle at 35% 35%, #60a5fa, #2563eb 55%, #1e1b4b)",
      glow: "0 0 55px rgba(59, 130, 246, 0.65), 0 0 110px rgba(37, 99, 235, 0.35)",
      ring: "rgba(96, 165, 250, 0.45)",
      badgeColor: "#93c5fd",
      anim: "geminiBreathe 2.6s ease-in-out infinite",
    },
    hearing: {
      gradient: "radial-gradient(circle at 35% 35%, #67e8f9, #06b6d4 45%, #2563eb 85%)",
      glow: "0 0 95px rgba(34, 211, 238, 0.95), 0 0 165px rgba(6, 182, 212, 0.7)",
      ring: "rgba(34, 211, 238, 0.85)",
      badgeColor: "#22d3ee",
      anim: "geminiHearPulse 0.65s ease-in-out infinite",
    },
    thinking: {
      gradient: "radial-gradient(circle at 35% 35%, #c084fc, #7c3aed 55%, #1e1b4b)",
      glow: "0 0 70px rgba(168, 85, 247, 0.8), 0 0 130px rgba(124, 58, 237, 0.5)",
      ring: "rgba(192, 132, 252, 0.45)",
      badgeColor: "#d8b4fe",
      anim: "geminiSpinPulse 1.4s ease-in-out infinite",
    },
    speaking: {
      gradient: "radial-gradient(circle at 35% 35%, #34d399, #06b6d4 50%, #3b82f6 85%)",
      glow: "0 0 85px rgba(52, 211, 153, 0.9), 0 0 155px rgba(6, 182, 212, 0.6)",
      ring: "rgba(52, 211, 153, 0.55)",
      badgeColor: "#6ee7b7",
      anim: "geminiSpeakWave 0.85s ease-in-out infinite",
    },
  }[phase];

  const showWaveBars = phase === "hearing" || phase === "speaking";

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
          50% { transform: scale(1.07); }
        }
        @keyframes geminiHearPulse {
          0%, 100% { transform: scale(1.06); }
          50% { transform: scale(1.22); }
        }
        @keyframes geminiRipple {
          0% { transform: scale(0.95); opacity: 0.85; }
          100% { transform: scale(1.95); opacity: 0; }
        }
        @keyframes geminiSpinPulse {
          0%, 100% { transform: scale(0.96) rotate(0deg); }
          50% { transform: scale(1.06) rotate(180deg); }
        }
        @keyframes geminiSpeakWave {
          0%, 100% { transform: scale(1.02); }
          50% { transform: scale(1.16); }
        }
        @keyframes voiceEqBar {
          0%, 100% { transform: scaleY(0.28); }
          50% { transform: scaleY(1); }
        }
      `}</style>

      <div style={{ textAlign: "center" }}>
        <div style={{ fontSize: "12px", letterSpacing: "0.14em", textTransform: "uppercase", color: "#38bdf8", fontWeight: 700 }}>
          COGNIGRAPH-AI Live Voice Teacher
        </div>
        <div style={{ fontSize: "13px", color: "#94a3b8", marginTop: "4px" }}>
          VTU BCS515B • Speak naturally or end call anytime
        </div>
      </div>

      <div style={{ position: "relative", width: "240px", height: "240px", display: "grid", placeItems: "center" }}>
        <div
          style={{
            position: "absolute",
            width: "184px",
            height: "184px",
            borderRadius: "50%",
            border: `2px solid ${orbTheme.ring}`,
            animation: phase === "hearing" ? "geminiRipple 0.95s ease-out infinite" : "geminiRipple 2.4s ease-out infinite",
          }}
        />
        {phase === "hearing" && (
          <div
            style={{
              position: "absolute",
              width: "184px",
              height: "184px",
              borderRadius: "50%",
              border: `2px solid ${orbTheme.ring}`,
              animation: "geminiRipple 0.95s ease-out 0.45s infinite",
            }}
          />
        )}
        <div
          style={{
            width: "156px",
            height: "156px",
            borderRadius: "50%",
            background: orbTheme.gradient,
            boxShadow: orbTheme.glow,
            animation: orbTheme.anim,
            transition: "background 250ms ease, box-shadow 250ms ease",
          }}
        />
      </div>

      <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: "16px", maxWidth: "90vw" }}>
        <div style={{ display: "flex", alignItems: "center", gap: "5px", height: "28px" }} aria-hidden="true">
          {[0, 1, 2, 3, 4, 5, 6].map((idx) => (
            <span
              key={idx}
              style={{
                width: "4px",
                height: "26px",
                borderRadius: "999px",
                background: orbTheme.badgeColor,
                transform: showWaveBars ? undefined : "scaleY(0.24)",
                animation: showWaveBars ? `voiceEqBar 0.55s ease-in-out ${idx * 0.08}s infinite` : "none",
                transition: "background 200ms ease",
              }}
            />
          ))}
        </div>

        <div
          role="status"
          style={{
            fontSize: "17px",
            fontWeight: 600,
            letterSpacing: "0.02em",
            color: orbTheme.badgeColor,
            textAlign: "center",
          }}
        >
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