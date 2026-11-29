import { useState } from "react";
import {
  EditReplayRequest,
  ForkDiffExport,
  ForkDiffResult,
  SessionSummary,
  TrajectoryStep,
  gatewayClient,
} from "../api/client";
import {
  buildShareCardSvg,
  computeLineDiff,
  renderShareCardPngDataUrl,
  triggerDownload,
} from "../utils/diff";

export interface TrajectoryPageProps {
  bindAddr: string;
  sessions: SessionSummary[];
  selectedSession: string | null;
  steps: TrajectoryStep[];
  onSelectSession: (sessionId: string) => void;
  onStepsChange: (steps: TrajectoryStep[]) => void;
  onNotice: (msg: string) => void;
  onError: (err: unknown, prefix?: string) => void;
}

export default function TrajectoryPage({
  bindAddr,
  sessions,
  selectedSession,
  steps,
  onSelectSession,
  onStepsChange,
  onNotice,
  onError,
}: TrajectoryPageProps) {
  const [forkModel, setForkModel] = useState("gpt-4o");
  const [forkingStep, setForkingStep] = useState<string | null>(null);
  const [diffResult, setDiffResult] = useState<ForkDiffResult | null>(null);
  const [diffViewMode, setDiffViewMode] = useState<"unified" | "split">("unified");
  const [redactOnExport, setRedactOnExport] = useState<boolean>(true);
  const [editingStepId, setEditingStepId] = useState<string | null>(null);
  const [editTargetModel, setEditTargetModel] = useState<string>("gpt-4o");
  const [editOverrideSystem, setEditOverrideSystem] = useState<string>("");
  const [editOverrideLastUser, setEditOverrideLastUser] = useState<string>("");
  const [editTrimBefore, setEditTrimBefore] = useState<string>("");
  const [replayingStep, setReplayingStep] = useState<string | null>(null);
  const [exportingEval, setExportingEval] = useState<boolean>(false);

  async function copyText(label: string, text: string) {
    try {
      await navigator.clipboard.writeText(text);
      onNotice(`Copied ${label} to clipboard.`);
    } catch {
      onNotice(`Clipboard unavailable — select and copy ${label} manually.`);
    }
  }

  async function openSession(sessionId: string) {
    onSelectSession(sessionId);
    setDiffResult(null);
    setEditingStepId(null);
    try {
      const st = await gatewayClient.getSessionSteps(sessionId);
      onStepsChange(st);
    } catch (e) {
      onError(e, "Load session failed");
    }
  }

  async function handleFork(stepId: string) {
    setForkingStep(stepId);
    try {
      const res = await gatewayClient.forkAndDiffStep(stepId, forkModel);
      setDiffResult(res);
      if (selectedSession) {
        const st = await gatewayClient.getSessionSteps(selectedSession);
        onStepsChange(st);
      }
    } catch (e) {
      onError(e, "Fork failed");
    } finally {
      setForkingStep(null);
    }
  }

  function toggleEditReplay(step: TrajectoryStep) {
    if (editingStepId === step.step_id) {
      setEditingStepId(null);
      return;
    }
    setEditingStepId(step.step_id);
    setEditTargetModel(forkModel.trim() || step.actual_model);
    setEditOverrideSystem("");
    setEditOverrideLastUser("");
    setEditTrimBefore("");
  }

  async function handleEditAndReplay(step: TrajectoryStep) {
    const targetModel = editTargetModel.trim() || forkModel.trim() || step.actual_model;
    let trimBefore: number | null = null;
    if (editTrimBefore.trim() !== "") {
      const parsed = Number.parseInt(editTrimBefore.trim(), 10);
      if (Number.isNaN(parsed) || parsed < 0) {
        onNotice("Trim Earlier Messages Before Index must be a non-negative integer.");
        return;
      }
      trimBefore = parsed;
    }

    const edit: EditReplayRequest = {
      target_model: targetModel,
      override_system: editOverrideSystem.trim() ? editOverrideSystem : null,
      override_last_user: editOverrideLastUser.trim() ? editOverrideLastUser : null,
      trim_messages_before: trimBefore,
    };

    setReplayingStep(step.step_id);
    try {
      const res = await gatewayClient.editAndReplayStep(step.step_id, edit);
      setDiffResult(res);
      setEditingStepId(null);
      if (selectedSession) {
        const st = await gatewayClient.getSessionSteps(selectedSession);
        onStepsChange(st);
      }
      onNotice(
        `Edit & Replay completed: ${res.original.actual_model} → ${res.forked.actual_model}.`
      );
    } catch (e) {
      onError(e, "Edit & Replay failed");
    } finally {
      setReplayingStep(null);
    }
  }

  async function handleExportEvalJsonl() {
    setExportingEval(true);
    try {
      const exp = await gatewayClient.exportEvalJsonl(selectedSession, 200, redactOnExport);
      const blob = new Blob([exp.jsonl], { type: "application/x-ndjson;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const suffix = selectedSession
        ? selectedSession.replace(/[^a-zA-Z0-9_-]/g, "_")
        : "all-sessions";
      triggerDownload(`loomgate-eval-${suffix}.jsonl`, url);
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      onNotice(
        `Exported ${exp.count} eval record(s) to JSONL (${
          exp.redacted ? `${exp.redactions_applied} redaction(s) applied` : "raw"
        }).`
      );
    } catch (e) {
      onError(e, "Export Eval JSONL failed");
    } finally {
      setExportingEval(false);
    }
  }

  async function fetchExportData(): Promise<ForkDiffExport | null> {
    if (!diffResult) return null;
    return await gatewayClient.exportForkDiffMarkdown(
      diffResult.original.step_id,
      diffResult.forked.step_id,
      redactOnExport
    );
  }

  async function handleCopyMarkdownReport() {
    try {
      const exp = await fetchExportData();
      if (!exp) return;
      await copyText("Markdown Fork & Diff Report", exp.markdown);
      onNotice(
        `Copied Markdown report (${
          exp.redacted
            ? `Guardrail redacted ${exp.redactions_applied} secret/PII item(s)`
            : "raw unredacted"
        }).`
      );
    } catch (e) {
      onNotice(`Export Markdown failed: ${String(e)}`);
    }
  }

  async function handleExportSvgCard() {
    if (!diffResult) return;
    try {
      const exp = await fetchExportData();
      if (!exp) return;
      const svg = buildShareCardSvg(
        diffResult,
        exp.sanitized_original_text,
        exp.sanitized_forked_text,
        exp.redacted,
        exp.redactions_applied
      );
      const blob = new Blob([svg], { type: "image/svg+xml;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      triggerDownload(
        `loomgate-diff-${diffResult.original.actual_model}-vs-${diffResult.forked.actual_model}.svg`,
        url
      );
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      onNotice(
        `Exported SVG share card (${
          exp.redacted ? `${exp.redactions_applied} redaction(s) applied` : "raw"
        }).`
      );
    } catch (e) {
      onNotice(`Export SVG failed: ${String(e)}`);
    }
  }

  async function handleExportPngCard() {
    if (!diffResult) return;
    try {
      const exp = await fetchExportData();
      if (!exp) return;
      const dataUrl = renderShareCardPngDataUrl(
        diffResult,
        exp.sanitized_original_text,
        exp.sanitized_forked_text,
        exp.redacted,
        exp.redactions_applied
      );
      triggerDownload(
        `loomgate-diff-${diffResult.original.actual_model}-vs-${diffResult.forked.actual_model}.png`,
        dataUrl
      );
      onNotice(
        `Exported PNG share card via pure Canvas 2D (${
          exp.redacted ? `${exp.redactions_applied} redaction(s) applied` : "raw"
        }).`
      );
    } catch (e) {
      onNotice(`Export PNG failed: ${String(e)}`);
    }
  }

  return (
    <div className="grid-2">
      <div className="card" style={{ overflow: "auto" }}>
        <div className="row" style={{ marginBottom: 10, flexWrap: "wrap" }}>
          <h3 style={{ margin: 0 }}>Local SQLite Sessions</h3>
          <button
            className="btn secondary"
            disabled={exportingEval}
            onClick={handleExportEvalJsonl}
          >
            {exportingEval ? "Exporting..." : "Export Eval JSONL"}
          </button>
        </div>
        <label
          style={{
            display: "flex",
            alignItems: "center",
            gap: 6,
            fontSize: 12,
            color: "var(--muted)",
            marginBottom: 12,
          }}
        >
          <input
            type="checkbox"
            checked={redactOnExport}
            onChange={(e) => setRedactOnExport(e.target.checked)}
          />
          Redact Secrets &amp; PII on Export (Guardrail)
        </label>
        {sessions.map((s) => {
          const totalIn = s.total_input_tokens + s.total_cache_read_tokens;
          const hitPct =
            totalIn > 0 ? Math.round((s.total_cache_read_tokens / totalIn) * 100) : 0;
          return (
            <div
              key={s.session_id}
              className={`session-item ${selectedSession === s.session_id ? "selected" : ""}`}
              onClick={() => openSession(s.session_id)}
            >
              <div className="row">
                <strong>{s.session_id}</strong>
                <span className="pill ok">KV {hitPct}%</span>
              </div>
              <div style={{ color: "var(--muted)", fontSize: 12, marginTop: 4 }}>
                {s.last_model} · {s.step_count} steps · {s.fork_count} forks
              </div>
            </div>
          );
        })}
        {sessions.length === 0 && (
          <p style={{ color: "var(--muted)" }}>
            No local trajectories yet. Send requests through {bindAddr} to populate.
          </p>
        )}
      </div>

      <div className="card" style={{ overflow: "auto" }}>
        <div className="row" style={{ marginBottom: 12 }}>
          <h3 style={{ margin: 0 }}>Turn → Step Timeline &amp; Fork/Diff</h3>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span style={{ color: "var(--muted)", fontSize: 12 }}>Fork target model:</span>
            <input
              value={forkModel}
              onChange={(e) => setForkModel(e.target.value)}
              placeholder="gpt-4o / gemini-2.5-pro / claude-sonnet-4-20250514"
            />
          </div>
        </div>

        {diffResult && (
          <div className="card" style={{ borderColor: "var(--accent)" }}>
            <div className="row" style={{ flexWrap: "wrap" }}>
              <strong>
                Fork Diff: {diffResult.original.actual_model} vs{" "}
                {diffResult.forked.actual_model}
              </strong>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span className="pill">
                  TTFT Δ: {diffResult.ttft_delta_ms >= 0 ? "+" : ""}
                  {diffResult.ttft_delta_ms} ms | Output Δ:{" "}
                  {diffResult.output_tokens_delta >= 0 ? "+" : ""}
                  {diffResult.output_tokens_delta} tok
                </span>
                <button
                  className={`btn ${diffViewMode === "unified" ? "" : "secondary"}`}
                  onClick={() => setDiffViewMode("unified")}
                >
                  Line Diff
                </button>
                <button
                  className={`btn ${diffViewMode === "split" ? "" : "secondary"}`}
                  onClick={() => setDiffViewMode("split")}
                >
                  Side-by-Side
                </button>
              </div>
            </div>
            <div className="row" style={{ marginTop: 10, flexWrap: "wrap" }}>
              <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12 }}>
                <input
                  type="checkbox"
                  checked={redactOnExport}
                  onChange={(e) => setRedactOnExport(e.target.checked)}
                />
                Redact Secrets &amp; PII before export (Guardrail)
              </label>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <button className="btn secondary" onClick={handleCopyMarkdownReport}>
                  Copy Markdown Report
                </button>
                <button className="btn secondary" onClick={handleExportSvgCard}>
                  Export SVG Card
                </button>
                <button className="btn" onClick={handleExportPngCard}>
                  Export PNG Card
                </button>
              </div>
            </div>
            {diffViewMode === "unified" ? (
              <div className="diff-box">
                {computeLineDiff(
                  diffResult.original.response_text || "",
                  diffResult.forked.response_text || ""
                ).map((dl, idx) => (
                  <div key={idx} className={`diff-line ${dl.kind}`}>
                    <span className="diff-ln">{dl.oldLine ?? ""}</span>
                    <span className="diff-ln">{dl.newLine ?? ""}</span>
                    <span className="diff-sigil">
                      {dl.kind === "add" ? "+" : dl.kind === "del" ? "-" : " "}
                    </span>
                    <span>{dl.text || " "}</span>
                  </div>
                ))}
              </div>
            ) : (
              <div className="diff-grid">
                <div>
                  <div style={{ fontSize: 12, color: "var(--muted)" }}>
                    Original ({diffResult.original.actual_model})
                  </div>
                  <pre>{diffResult.original.response_text}</pre>
                </div>
                <div>
                  <div style={{ fontSize: 12, color: "var(--muted)" }}>
                    Forked ({diffResult.forked.actual_model})
                  </div>
                  <pre>{diffResult.forked.response_text}</pre>
                </div>
              </div>
            )}
          </div>
        )}

        {steps.map((st) => {
          const totalIn = st.input_tokens + st.cache_read_tokens;
          const hitPct = totalIn > 0 ? Math.round((st.cache_read_tokens / totalIn) * 100) : 0;
          return (
            <div
              key={st.step_id}
              className={`step-card ${st.parent_step_id ? "fork" : ""}`}
            >
              <div className="row">
                <div>
                  <strong>
                    Turn {st.turn_index} {st.parent_step_id ? "(Fork)" : ""}
                  </strong>{" "}
                  <span className="pill">{st.actual_model}</span>{" "}
                  <span className="pill">{st.channel_id}</span>{" "}
                  <span className="pill ok">KV {hitPct}%</span>{" "}
                  <span className="pill">{st.ttft_ms} ms</span>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <button
                    className={`btn ${editingStepId === st.step_id ? "" : "secondary"}`}
                    disabled={replayingStep === st.step_id}
                    onClick={() => toggleEditReplay(st)}
                  >
                    {editingStepId === st.step_id ? "Close Editor" : "Edit & Replay"}
                  </button>
                  <button
                    className="btn secondary"
                    disabled={forkingStep === st.step_id}
                    onClick={() => handleFork(st.step_id)}
                  >
                    {forkingStep === st.step_id ? "Forking..." : `Fork → ${forkModel}`}
                  </button>
                </div>
              </div>
              {editingStepId === st.step_id && (
                <div
                  className="card"
                  style={{
                    marginTop: 10,
                    marginBottom: 8,
                    borderColor: "var(--accent)",
                  }}
                >
                  <div className="row" style={{ marginBottom: 10 }}>
                    <strong>Edit &amp; Replay Step #{st.turn_index}</strong>
                    <span className="pill">{st.step_id}</span>
                  </div>
                  <div style={{ display: "grid", gap: 10 }}>
                    <div className="row" style={{ flexWrap: "wrap" }}>
                      <label style={{ display: "flex", flexDirection: "column", gap: 4, flex: 1, minWidth: 200 }}>
                        <span style={{ fontSize: 12, color: "var(--muted)" }}>Target Model</span>
                        <input
                          className="input"
                          value={editTargetModel}
                          onChange={(e) => setEditTargetModel(e.target.value)}
                          placeholder="gpt-4o / gemini-2.5-pro / claude-sonnet-4-20250514"
                        />
                      </label>
                      <label style={{ display: "flex", flexDirection: "column", gap: 4, width: 220 }}>
                        <span style={{ fontSize: 12, color: "var(--muted)" }}>
                          Trim Earlier Messages Before Index (optional)
                        </span>
                        <input
                          className="input"
                          type="number"
                          min={0}
                          value={editTrimBefore}
                          onChange={(e) => setEditTrimBefore(e.target.value)}
                          placeholder="e.g. 2"
                        />
                      </label>
                    </div>
                    <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                      <span style={{ fontSize: 12, color: "var(--muted)" }}>
                        Override System Prompt (optional)
                      </span>
                      <textarea
                        className="textarea"
                        rows={3}
                        value={editOverrideSystem}
                        onChange={(e) => setEditOverrideSystem(e.target.value)}
                        placeholder="Leave blank to keep original system prompt"
                        style={{
                          background: "var(--bg)",
                          color: "var(--text)",
                          border: "1px solid var(--border)",
                          borderRadius: 6,
                          padding: "6px 10px",
                          fontSize: 13,
                          fontFamily: "inherit",
                          resize: "vertical",
                        }}
                      />
                    </label>
                    <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                      <span style={{ fontSize: 12, color: "var(--muted)" }}>
                        Override Last User Prompt (optional)
                      </span>
                      <textarea
                        className="textarea"
                        rows={3}
                        value={editOverrideLastUser}
                        onChange={(e) => setEditOverrideLastUser(e.target.value)}
                        placeholder="Leave blank to keep original last user prompt"
                        style={{
                          background: "var(--bg)",
                          color: "var(--text)",
                          border: "1px solid var(--border)",
                          borderRadius: 6,
                          padding: "6px 10px",
                          fontSize: 13,
                          fontFamily: "inherit",
                          resize: "vertical",
                        }}
                      />
                    </label>
                    <div className="row" style={{ justifyContent: "flex-end" }}>
                      <button
                        className="btn secondary"
                        disabled={replayingStep === st.step_id}
                        onClick={() => setEditingStepId(null)}
                      >
                        Cancel
                      </button>
                      <button
                        className="btn"
                        disabled={replayingStep === st.step_id}
                        onClick={() => handleEditAndReplay(st)}
                      >
                        {replayingStep === st.step_id ? "Replaying..." : "Run Edit & Replay"}
                      </button>
                    </div>
                  </div>
                </div>
              )}
              <pre style={{ marginTop: 8 }}>{st.response_text || "(empty response)"}</pre>
            </div>
          );
        })}
      </div>
    </div>
  );
}
