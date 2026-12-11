import { useEffect, useState } from 'react';
import { motion, useReducedMotion } from 'motion/react';
import { AlertTriangle, BookOpenText, BrainCircuit, Calculator, Play, RotateCcw } from 'lucide-react';
import { api } from '../api.js';
import { PageHeader } from '../components/ui/page.jsx';
import { Button } from '../components/ui/button.jsx';
import { Badge } from '../components/ui/badge.jsx';
import { SegmentedControl } from '../components/ui/segmented.jsx';
import { AiSummary } from '../components/ui/ai-summary.jsx';
import { cn } from '../lib/cn.js';

const MODES = [
  { id: 'facts', label: 'Facts' },
  { id: 'plan', label: 'Plan' },
  { id: 'answer', label: 'Answer' },
];

/* Every collapsible stage of a run: label, icon, and what it shows. */
const STAGES = [
  { key: 'query_plan', title: '1 · Query plan', icon: BrainCircuit, hint: 'How the classifier understood the question' },
  { key: 'bi_json', title: '2 · BI computed result', icon: Calculator, hint: 'Deterministic pandas figures fed to the analyst model' },
  { key: 'answer', title: '3 · Analyst answer', icon: BookOpenText, hint: 'The LLM narrating only the figures above' },
];

function Json({ value, maxHeight = 420 }) {
  return (
    <pre
      className="ob-scroll-x overflow-auto rounded-[var(--ob-radius-md)] border border-line bg-surface-2 p-3 font-mono text-[0.75rem] leading-relaxed whitespace-pre-wrap break-words"
      style={{ maxHeight }}
    >
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

function Stage({ stage, run, open, onToggle }) {
  const Icon = stage.icon;
  const body = run?.result?.[stage.key];
  const empty = body === undefined || body === null;
  return (
    <section className="ob-card overflow-hidden">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={open}
        className="flex w-full items-center gap-2.5 px-4 py-3 text-left"
      >
        <Icon className="size-4 shrink-0 text-roast" aria-hidden />
        <span className="text-[0.88rem] font-semibold">{stage.title}</span>
        {!empty && stage.key === 'query_plan' ? (
          <Badge tone="roast">{body.intent}</Badge>
        ) : null}
        {!empty && stage.key === 'bi_json' ? (
          <Badge tone={body.status === 'ok' ? 'success' : 'warning'}>{body.status}</Badge>
        ) : null}
        {empty ? <Badge>not run</Badge> : null}
        <span className="ml-auto text-[0.7rem] text-muted">{open ? 'collapse' : 'expand'}</span>
      </button>
      {open ? (
        <div className="border-t border-line px-4 py-3">
          <p className="mb-2 text-[0.72rem] text-muted">{stage.hint}</p>
          {stage.key === 'answer' ? (
            empty ? <p className="text-[0.84rem] text-muted">Run with the analyst step to see the answer.</p>
              : <AiSummary text={body} />
          ) : (
            empty ? <p className="text-[0.84rem] text-muted">This stage produced nothing for the current mode.</p>
              : <Json value={body} />
          )}
        </div>
      ) : null}
    </section>
  );
}

export default function Workbench() {
  const [days, setDays] = useState(30);
  const [question, setQuestion] = useState('Which products sold best in the last 7 days?');
  const [mode, setMode] = useState('facts');
  const [run, setRun] = useState(null); // {kind, query, ms, result, error}
  const [history, setHistory] = useState(() => {
    try {
      return JSON.parse(localStorage.getItem('ob-workbench-history') ?? '[]');
    } catch {
      return [];
    }
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [openStages, setOpenStages] = useState(() => new Set(['query_plan', 'bi_json', 'answer']));
  const reduceMotion = useReducedMotion();

  useEffect(() => {
    localStorage.setItem('ob-workbench-history', JSON.stringify(history.slice(0, 20)));
  }, [history]);

  const record = (entry) => setHistory((h) => [entry, ...h].slice(0, 20));

  const runFacts = async () => {
    setBusy(true);
    setError(null);
    const started = performance.now();
    try {
      const result = await api.get(`/intelligence/facts?days=${days}`);
      const entry = { kind: 'facts', query: `analytics snapshot · last ${days} days`,
        ms: Math.round(performance.now() - started), at: new Date().toISOString(), result };
      setRun(entry);
      record(entry);
    } catch (exc) {
      setError(exc.message);
    } finally {
      setBusy(false);
    }
  };

  const runAgent = async (withAnswer) => {
    if (!question.trim()) return;
    setBusy(true);
    setError(null);
    const started = performance.now();
    try {
      const result = await api.post('/intelligence/agent', { question: question.trim() });
      if (!withAnswer) {
        // Drop the narrated answer so the panel reflects a plan-only run.
        result.answer = null;
      }
      const entry = { kind: withAnswer ? 'agent+answer' : 'agent plan', query: question.trim(),
        ms: Math.round(performance.now() - started), at: new Date().toISOString(), result };
      setRun(entry);
      record(entry);
    } catch (exc) {
      setError(exc.message);
    } finally {
      setBusy(false);
    }
  };

  const execute = () => {
    if (mode === 'facts') runFacts();
    else runAgent(mode === 'answer');
  };

  const replay = (entry) => {
    setRun(entry);
    if (entry.kind === 'facts') {
      setMode('facts');
    } else {
      setMode(entry.kind === 'agent+answer' ? 'answer' : 'plan');
      setQuestion(entry.query);
    }
  };

  const running = busy;

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        eyebrow="Developer view"
        title="Workbench"
        subtitle="Run an analytics query and watch each stage: the deterministic pandas result, the agent's query plan, the BI figures it computes, and the AI narration on top."
      />

      <section className="ob-card flex flex-col gap-4 p-4">
        <SegmentedControl
          value={mode}
          onChange={setMode}
          options={MODES}
          label="Query mode"
          className="self-start"
        />

        {mode === 'facts' ? (
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1.5 text-[0.78rem] text-muted">
              Window (days)
              <input
                type="number"
                min="1"
                max="3650"
                value={days}
                onChange={(e) => setDays(Number(e.target.value) || 1)}
                className="ob-input w-32"
              />
            </label>
            <Button onClick={runFacts} disabled={running}>
              <Play className="size-4" aria-hidden />
              Run facts query
            </Button>
          </div>
        ) : (
          <div className="flex flex-col gap-2">
            <textarea
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              rows={2}
              maxLength={600}
              placeholder="Ask a business question the agent will plan and compute…"
              className="ob-input resize-none text-[0.9rem]"
            />
            <div className="flex flex-wrap gap-2">
              <Button onClick={() => runAgent(false)} disabled={running || !question.trim()}>
                <Play className="size-4" aria-hidden />
                Run plan + BI only
              </Button>
              <Button variant="secondary" onClick={() => runAgent(true)} disabled={running || !question.trim()}>
                <BrainCircuit className="size-4" aria-hidden />
                {running ? 'Running…' : 'Full run with AI answer'}
              </Button>
            </div>
          </div>
        )}

        {error ? (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-[var(--ob-radius-md)] border border-rouge/35 bg-[color-mix(in_srgb,var(--ob-danger)_9%,var(--ob-surface))] px-4 py-3 text-[0.84rem]">
            <span className="flex items-start gap-2.5">
              <AlertTriangle className="mt-0.5 size-4 shrink-0 text-rouge" aria-hidden />
              {error}
            </span>
            <Button variant="secondary" size="sm" onClick={execute} disabled={busy}>
              <RotateCcw className="size-3.5" aria-hidden />
              Retry
            </Button>
          </div>
        ) : null}
      </section>

      {run ? (
        <motion.section
          className="flex flex-col gap-3"
          {...(reduceMotion ? {} : { initial: { opacity: 0, y: 8 }, animate: { opacity: 1, y: 0 }, transition: { duration: 0.25 } })}
        >
          <div className="flex flex-wrap items-center gap-2 text-[0.78rem] text-muted">
            <Badge tone="gold">{run.kind}</Badge>
            <span className="min-w-0 truncate font-mono">{run.query}</span>
            <span className="ml-auto shrink-0 tabular-nums">
              {(run.result.timings?.total_ms ?? run.ms)} ms total
            </span>
          </div>
          {STAGES.map((stage) => (
            <Stage
              key={stage.key}
              stage={stage}
              run={run}
              open={openStages.has(stage.key)}
              onToggle={() =>
                setOpenStages((current) => {
                  const next = new Set(current);
                  if (next.has(stage.key)) next.delete(stage.key);
                  else next.add(stage.key);
                  return next;
                })
              }
            />
          ))}
        </motion.section>
      ) : null}

      {history.length ? (
        <section className="ob-card overflow-hidden">
          <header className="flex items-center justify-between border-b border-line px-4 py-3">
            <h2 className="text-[0.88rem] font-semibold">Recent runs</h2>
            <button
              type="button"
              onClick={() => setHistory([])}
              className="text-[0.72rem] text-muted transition-colors hover:text-rouge"
            >
              Clear
            </button>
          </header>
          <ul className="divide-y divide-line">
            {history.map((entry, i) => (
              <li key={`${entry.at}-${i}`}>
                <button
                  type="button"
                  onClick={() => replay(entry)}
                  className={cn(
                    'flex w-full items-center gap-3 px-4 py-2.5 text-left text-[0.82rem] transition-colors hover:bg-surface-2',
                    run?.at === entry.at && 'bg-surface-2',
                  )}
                >
                  <Badge tone={entry.kind === 'facts' ? 'success' : 'roast'}>{entry.kind}</Badge>
                  <span className="min-w-0 flex-1 truncate">{entry.query}</span>
                  <span className="shrink-0 tabular-nums text-[0.72rem] text-muted">{entry.ms} ms</span>
                  <span className="shrink-0 text-[0.72rem] text-muted">
                    {new Date(entry.at).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' })}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
