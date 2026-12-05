import React from "react";
import { CheckCircle2, AlertTriangle, Compass, Lock } from "lucide-react";

const STATUS_STYLES = {
  mastered: {
    border: "#10b981",
    bg: "rgba(16, 185, 129, 0.14)",
    badge: "#10b981",
    label: "Mastered",
    Icon: CheckCircle2,
  },
  active: {
    border: "#3b82f6",
    bg: "rgba(59, 130, 246, 0.18)",
    badge: "#3b82f6",
    label: "Active Focus",
    Icon: Compass,
  },
  struggling: {
    border: "#ef4444",
    bg: "rgba(239, 68, 68, 0.16)",
    badge: "#ef4444",
    label: "Struggling",
    Icon: AlertTriangle,
  },
  pending: {
    border: "#334155",
    bg: "rgba(30, 41, 59, 0.6)",
    badge: "#64748b",
    label: "Pending",
    Icon: Lock,
  },
};

export default function DagGraph({ nodes = {}, activeNode, onSelectNode }) {
  const modules = [1, 2, 3, 4, 5];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "14px" }}>
      {modules.map((mod) => {
        const modEntries = Object.entries(nodes).filter(
          ([, data]) => data.module === mod
        );
        if (modEntries.length === 0) return null;

        return (
          <div
            key={mod}
            style={{
              background: "#0f172a",
              border: "1px solid #1e293b",
              borderRadius: "10px",
              padding: "10px 12px",
            }}
          >
            <div
              style={{
                fontSize: "11px",
                fontWeight: 700,
                letterSpacing: "0.06em",
                color: "#94a3b8",
                textTransform: "uppercase",
                marginBottom: "8px",
              }}
            >
              Module {mod} — BCS515B
            </div>

            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fit, minmax(175px, 1fr))",
                gap: "8px",
              }}
            >
              {modEntries.map(([nodeId, data]) => {
                const isCurrent = nodeId === activeNode;
                const styleKey = isCurrent ? "active" : data.status || "pending";
                const cfg = STATUS_STYLES[styleKey] || STATUS_STYLES.pending;
                const Icon = cfg.Icon;

                return (
                  <div
                    key={nodeId}
                    role="button"
                    tabIndex={0}
                    aria-label={`Switch tutoring topic to ${data.title}`}
                    aria-pressed={isCurrent}
                    onClick={() => onSelectNode?.(nodeId)}
                    onKeyDown={(event) => {
                      if (event.key === "Enter" || event.key === " ") {
                        event.preventDefault();
                        onSelectNode?.(nodeId);
                      }
                    }}
                    data-testid={`dag-node-${nodeId}`}
                    data-active={isCurrent ? "true" : "false"}
                    style={{
                      width: "100%",
                      boxSizing: "border-box",
                      border: `1.5px solid ${cfg.border}`,
                      background: cfg.bg,
                      borderRadius: "8px",
                      padding: "8px 10px",
                      boxShadow: isCurrent
                        ? "0 0 14px rgba(59, 130, 246, 0.35)"
                        : "none",
                      transition: "all 0.2s ease",
                      cursor: onSelectNode ? "pointer" : "default",
                    }}
                  >
                    <div
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        marginBottom: "4px",
                      }}
                    >
                      <span
                        style={{
                          fontSize: "10px",
                          fontFamily: "monospace",
                          color: "#cbd5e1",
                        }}
                      >
                        {nodeId}
                      </span>
                      <Icon size={14} color={cfg.badge} />
                    </div>

                    <div
                      style={{
                        fontSize: "12px",
                        fontWeight: 600,
                        color: "#f8fafc",
                        lineHeight: 1.3,
                        marginBottom: "6px",
                      }}
                    >
                      {data.title}
                    </div>

                    {/* Mastery Progress Bar */}
                    <div
                      style={{
                        height: "4px",
                        background: "#1e293b",
                        borderRadius: "999px",
                        overflow: "hidden",
                        marginBottom: "4px",
                      }}
                    >
                      <div
                        style={{
                          width: `${Math.round((data.mastery || 0) * 100)}%`,
                          height: "100%",
                          background: cfg.badge,
                        }}
                      />
                    </div>

                    <div
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        fontSize: "10px",
                        color: "#94a3b8",
                      }}
                    >
                      <span>Mastery: {Math.round((data.mastery || 0) * 100)}%</span>
                      <span>
                        {data.prereqs?.length > 0
                          ? `← ${data.prereqs.join(", ")}`
                          : "Root"}
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        );
      })}
    </div>
  );
}
