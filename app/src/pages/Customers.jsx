import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { motion, useReducedMotion } from 'motion/react';
import { Mail, MessageSquareText, Phone, Plus, Sparkles, Users } from 'lucide-react';
import { api, day, money } from '../api.js';
import { useApi } from '../useApi.js';
import { Page, PageHeader } from '../components/ui/page.jsx';
import { BentoCard, BentoGrid } from '../components/ui/bento.jsx';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card.jsx';
import { Button } from '../components/ui/button.jsx';
import { Field, Input, Select, Textarea } from '../components/ui/field.jsx';
import { Table, TBody, TD, TH, THead, TR, TableScroll } from '../components/ui/table.jsx';
import { Badge, StatusBadge } from '../components/ui/badge.jsx';
import { SegmentedControl } from '../components/ui/segmented.jsx';
import { SkeletonRows } from '../components/ui/skeleton.jsx';
import { Alert } from '../components/ui/alert.jsx';
import { EmptyState } from '../components/ui/empty-state.jsx';
import { digitsOf, phoneOk } from '../lib/phone.js';

const TABS = [
  { id: 'accounts', label: 'Accounts' },
  { id: 'reviews', label: 'Reviews' },
];

const SENTIMENT_TONES = { positive: 'success', negative: 'danger', neutral: 'neutral' };

const SENTIMENTS = [
  { id: 'all', label: 'All' },
  { id: 'negative', label: 'Negative' },
  { id: 'neutral', label: 'Neutral' },
  { id: 'positive', label: 'Positive' },
];

const QUEUE = [
  { id: 'all', label: 'Any analysis state' },
  { id: 'pending', label: 'Awaiting analysis' },
  { id: 'done', label: 'Analysed' },
  { id: 'failed', label: 'Write failed' },
];

const SOURCES = ['OrderBook', 'Google', 'Zomato', 'Swiggy', 'In person'];

/** What the model said about one review, whichever route produced it. POST
 *  /reviews nests the verdict under ai_reviewer; POST /reviews/analyze answers
 *  with the same fields at the top level. */
const verdictOf = (payload) => ({
  reviewId: payload.review_id,
  sentiment: payload.ai_reviewer?.sentiment ?? payload.sentiment ?? null,
  products: Object.entries(
    payload.ai_reviewer?.product_reviews ?? payload.product_reviews ?? {},
  ).map(([name, words]) => ({ name, words })),
  suggestions: payload.ai_reviewer?.suggestions ?? payload.product_suggestions ?? [],
  productIds: payload.ai_reviewer?.product_ids ?? payload.product_ids ?? [],
  status: payload.analysis_status,
  writeError: payload.write_error,
  ms: payload.timings?.total_ms,
  person: payload.person,
  orderNo: payload.order_no,
});

function SentimentBadge({ sentiment }) {
  if (!sentiment) return <Badge>no verdict</Badge>;
  return (
    <Badge tone={SENTIMENT_TONES[sentiment] ?? 'neutral'} dot>
      {sentiment}
    </Badge>
  );
}

function QueueBadge({ status }) {
  if (status === 'done') return null;
  return (
    <Badge tone={status === 'failed' ? 'danger' : 'warning'}>
      {status === 'failed' ? 'analysis failed' : 'not analysed'}
    </Badge>
  );
}

function Stars({ rating }) {
  const value = Number(rating);
  if (!value) return null;
  return (
    <span className="text-[0.76rem] text-gold" aria-label={`${value} out of 5`}>
      {'★'.repeat(value)}
      <span className="text-line-2">{'★'.repeat(5 - value)}</span>
    </span>
  );
}

/** The answer the analyzer gave: sentiment, the customer's own words per product,
 *  and the catalogue rows that wording did not resolve to yet. */
function AnalysisResult({ result }) {
  const reduceMotion = useReducedMotion();
  return (
    <motion.div
      className="mt-4"
      {...(reduceMotion ? {} : { initial: { opacity: 0, y: 8 }, animate: { opacity: 1, y: 0 }, transition: { duration: 0.25 } })}
    >
      <div className="flex flex-wrap items-center gap-2 text-[0.76rem] text-muted">
        <SentimentBadge sentiment={result.sentiment} />
        <span className="font-medium text-ink">AI verdict</span>
        {result.person ? <span>· {result.person}</span> : null}
        {result.orderNo ? <span>· order {result.orderNo}</span> : null}
        {result.reviewId ? <span className="font-mono">· {result.reviewId}</span> : null}
        {result.ms ? <span className="ml-auto tabular-nums">{result.ms} ms</span> : null}
      </div>

      {result.products.length ? (
        <ul className="mt-3 flex flex-col gap-2">
          {result.products.map((p) => (
            <li key={p.name} className="flex flex-wrap items-baseline gap-2">
              <Badge tone="roast">{p.name}</Badge>
              <span className="text-[0.85rem] text-[var(--ob-text-secondary)]">“{p.words}”</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="mt-3 text-[0.84rem] text-muted">
          No product was named — the review is about service, delivery or the visit rather than an item.
        </p>
      )}

      {result.productIds.length ? (
        <p className="mt-2 text-[0.74rem] text-muted">
          Matched to catalogue ids: {result.productIds.join(', ')}
        </p>
      ) : null}

      {result.suggestions.length ? (
        <div className="mt-3 rounded-[var(--ob-radius-md)] border border-line bg-surface-2/70 px-3 py-2.5">
          <p className="text-[0.74rem] text-muted">
            Wording that matched no product row — a person confirms these, they are never stored:
          </p>
          <ul className="mt-1.5 flex flex-col gap-1 text-[0.8rem]">
            {result.suggestions.map((row) => (
              <li key={row.mentioned_as}>
                <span className="font-medium">“{row.mentioned_as}”</span>
                {' → '}
                {(row.suggestions ?? []).map((hit, i) => (
                  <span key={hit.product_id}>
                    {i ? ' / ' : ''}
                    {hit.product} ({hit.sku || hit.product_id})
                  </span>
                ))}
                {row.suggestions?.length ? null : <span className="text-muted">nothing close in the catalog</span>}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {result.status !== 'done' ? (
        <Alert className="mt-3" tone="error" title="Verdict not saved on the review row">
          {result.writeError || 'The agent answered but the store rejected the write.'}
        </Alert>
      ) : null}
    </motion.div>
  );
}

function ReviewComposer({ prefill, onDone, onResult }) {
  const [form, setForm] = useState({ text: '', person: '', order_no: '', rating: '', source: SOURCES[0] });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  // A customer picked on the Accounts tab is the likely reviewer; keep their
  // number in the field rather than making the team retype it.
  useEffect(() => {
    if (prefill) setForm((f) => ({ ...f, person: prefill }));
  }, [prefill]);

  const analyze = async (event) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const payload = await api.post('/reviews', {
        text: form.text.trim(),
        person: form.person.trim() || null,
        order_no: form.order_no.trim() || null,
        rating: form.rating ? Number(form.rating) : null,
        source: form.source,
      });
      onResult(verdictOf(payload));
      setForm({ ...form, text: '', order_no: '' });
      onDone();
    } catch (e) {
      // The wording stays in the box: a bad order number must not lose the review.
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card as="form" onSubmit={analyze} className="p-0">
      <CardHeader>
        <div className="flex items-center gap-2">
          <Sparkles className="size-4 text-roast" aria-hidden />
          <CardTitle>AI review analyzer</CardTitle>
        </div>
        <span className="text-[0.78rem] text-muted">Type once — it records, analyses, and stores the verdict</span>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <Field
          label="What did the customer say?"
          htmlFor="review_text"
          hint="Paste the Google/Zomato comment or what they said at the counter. The agent keeps their wording."
        >
          <Textarea
            id="review_text"
            name="review_text"
            rows={3}
            maxLength={5000}
            placeholder="Cold coffee, and the sandwich took forty minutes…"
            value={form.text}
            onChange={(e) => setForm({ ...form, text: e.target.value })}
            required
          />
        </Field>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="Who wrote it" htmlFor="review_person" hint="Name or mobile. Matches an account, or makes one.">
            <Input id="review_person" name="review_person" maxLength={120} placeholder="Optional"
              value={form.person} onChange={(e) => setForm({ ...form, person: e.target.value })} />
          </Field>
          <Field label="Order number" htmlFor="review_order" hint="Optional. Links the review to that bill.">
            <Input id="review_order" name="review_order" maxLength={40} placeholder="BC-1061"
              value={form.order_no} onChange={(e) => setForm({ ...form, order_no: e.target.value })} />
          </Field>
          <Field label="Rating" htmlFor="review_rating">
            <Select id="review_rating" name="review_rating" value={form.rating}
              onChange={(e) => setForm({ ...form, rating: e.target.value })}>
              <option value="">Unrated</option>
              {[5, 4, 3, 2, 1].map((n) => <option key={n} value={n}>{n} / 5</option>)}
            </Select>
          </Field>
          <Field label="Where it came from" htmlFor="review_source">
            <Select id="review_source" name="review_source" value={form.source}
              onChange={(e) => setForm({ ...form, source: e.target.value })}>
              {SOURCES.map((s) => <option key={s} value={s}>{s}</option>)}
            </Select>
          </Field>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={busy || !form.text.trim()}>
            <Sparkles className="size-4" aria-hidden />
            {busy ? 'Analysing…' : 'AI Review Analyzer'}
          </Button>
          {form.text || form.person || form.order_no ? (
            <Button type="button" variant="ghost" onClick={() => setForm({ text: '', person: '', order_no: '', rating: '', source: form.source })}>
              Clear
            </Button>
          ) : null}
        </div>
        {error ? <Alert tone="error" title="Could not analyse the review">{error}</Alert> : null}
      </CardContent>
    </Card>
  );
}

function ReviewsPanel({ customers, selectedCustomer }) {
  const [sentiment, setSentiment] = useState('all');
  const [status, setStatus] = useState('all');
  const [customer, setCustomer] = useState('');
  const [search, setSearch] = useState('');
  const [debounced, setDebounced] = useState('');
  const [result, setResult] = useState(null);
  const [busyId, setBusyId] = useState(null);
  const [listError, setListError] = useState(null);
  const [notice, setNotice] = useState(null);

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(search.trim()), 220);
    return () => clearTimeout(timer);
  }, [search]);

  // Opening the tab from a picked account shows that account's reviews first.
  useEffect(() => {
    if (selectedCustomer) setCustomer(String(selectedCustomer));
  }, [selectedCustomer]);

  const query = useMemo(() => {
    const params = new URLSearchParams({ limit: '60' });
    if (sentiment !== 'all') params.set('sentiment', sentiment);
    if (status !== 'all') params.set('status', status);
    if (customer) params.set('customer_id', customer);
    if (debounced) params.set('q', debounced);
    return params.toString();
  }, [sentiment, status, customer, debounced]);

  const { data, error, loading, reload } = useApi(`/reviews?${query}`);
  const rows = data?.reviews ?? [];
  const stats = data?.stats;

  const analyseOne = async (review) => {
    setBusyId(review.id);
    setListError(null);
    setNotice(null);
    try {
      setResult(verdictOf(await api.post('/reviews/analyze', { review_id: review.id })));
      reload();
    } catch (e) {
      setListError(`${review.id}: ${e.message}`);
    } finally {
      setBusyId(null);
    }
  };

  const analyseQueue = async () => {
    setBusyId('queue');
    setListError(null);
    try {
      const out = await api.post(`/reviews/backfill?limit=${Math.min(stats?.pending ?? 1, 20)}`);
      setNotice(out.failed?.length
        ? `${out.analysed} analysed, ${out.failed.length} failed (${out.failed[0].error}).`
        : `${out.analysed} reviews analysed; ${out.remaining} still queued.`);
      setResult(null);
      reload();
    } catch (e) {
      setListError(e.message);
    } finally {
      setBusyId(null);
    }
  };

  return (
    <>
      <ReviewComposer
        prefill={customers.find((c) => String(c.id) === String(selectedCustomer))?.phone || ''}
        onDone={reload}
        onResult={(verdict) => { setResult(verdict); setNotice(null); }}
      />

      {result ? (
        <Card className="p-0">
          <CardHeader>
            <CardTitle>Latest analysis</CardTitle>
            <button type="button" onClick={() => setResult(null)}
              className="text-[0.74rem] text-muted transition-colors hover:text-rouge">
              clear
            </button>
          </CardHeader>
          <CardContent className="pt-0">
            <AnalysisResult result={result} />
          </CardContent>
        </Card>
      ) : null}

      <BentoGrid>
        <BentoCard span={12} className="overflow-hidden p-0">
          <CardHeader>
            <div>
              <CardTitle>Latest reviews</CardTitle>
              {stats ? (
                <p className="mt-1 text-[0.78rem] text-muted">
                  {stats.shown < stats.total
                    ? `Showing ${stats.shown} of ${stats.total} stored`
                    : `${stats.total} stored`} · {stats.negative} negative, {stats.neutral} neutral,{` `}
                  {stats.positive} positive · {stats.pending} still awaiting analysis
                </p>
              ) : (
                <p className="mt-1 text-[0.78rem] text-muted">Loading…</p>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {stats?.pending ? (
                <Button variant="secondary" size="sm" onClick={analyseQueue} disabled={busyId === 'queue'}>
                  <Sparkles className="size-3.5" aria-hidden />
                  {busyId === 'queue' ? 'Working…' : `Analyse ${Math.min(stats.pending, 20)} queued`}
                </Button>
              ) : null}
              <Button variant="ghost" size="sm" onClick={reload}>Refresh</Button>
            </div>
          </CardHeader>

          <div className="flex flex-wrap items-end gap-3 border-t border-line px-5 py-3">
            <SegmentedControl label="Sentiment" value={sentiment} onChange={setSentiment} options={SENTIMENTS} />
            <Select aria-label="Analysis state" value={status} onChange={(e) => setStatus(e.target.value)}
              className="w-auto min-h-9 py-1 text-[0.82rem]">
              {QUEUE.map((option) => <option key={option.id} value={option.id}>{option.label}</option>)}
            </Select>
            <Select aria-label="Customer" value={customer} onChange={(e) => setCustomer(e.target.value)}
              className="w-auto min-h-9 py-1 text-[0.82rem]">
              <option value="">All customers</option>
              {customers.map((c) => <option key={c.id} value={c.id}>{c.display}</option>)}
            </Select>
            <Input aria-label="Search reviews" placeholder="Search review text" value={search}
              onChange={(e) => setSearch(e.target.value)} className="w-56 min-h-9 py-1 text-[0.82rem]" />
          </div>

          {error || listError ? (
            <div className="px-5 pb-4">
              <Alert tone="error" title="Could not load reviews">{error ?? listError}</Alert>
            </div>
          ) : null}

          {notice ? (
            <div className="px-5 pb-4">
              <Alert tone="info" title="Analysis queue">{notice}</Alert>
            </div>
          ) : null}

          {loading && !rows.length ? (
            <div className="p-5"><SkeletonRows rows={5} /></div>
          ) : rows.length === 0 ? (
            <div className="p-5">
              <EmptyState
                icon={MessageSquareText}
                title="No reviews here yet"
                description="Type one above and the analyzer stores its verdict beside it. Reviews imported into crm_reviews show up in this list too."
              />
            </div>
          ) : (
            <ul className="divide-y divide-line">
              {rows.map((r) => (
                <li key={r.id} className="px-5 py-4">
                  <div className="flex flex-wrap items-center gap-2 text-[0.76rem] text-muted">
                    <span className="font-medium text-ink">{r.customer?.display || 'Anonymous'}</span>
                    <span>{r.day ? day(r.day) : 'no date'}</span>
                    {r.source ? <span>· {r.source}</span> : null}
                    <Stars rating={r.rating} />
                    <SentimentBadge sentiment={r.sentiment} />
                    <QueueBadge status={r.analysis_status} />
                    {r.orders?.length ? (
                      <span className="flex items-center gap-1">
                        {r.orders.map((o) => <Badge key={o.id}>{o.order_no}</Badge>)}
                      </span>
                    ) : null}
                    {r.analysis_status !== 'done' ? (
                      <Button variant="secondary" size="sm" className="ml-auto"
                        disabled={busyId === r.id} onClick={() => analyseOne(r)}>
                        <Sparkles className="size-3.5" aria-hidden />
                        {busyId === r.id ? 'Analysing…' : 'Analyse'}
                      </Button>
                    ) : null}
                  </div>
                  <p className="mt-2 text-[0.86rem] leading-snug">{r.text}</p>
                  {r.products?.length ? (
                    <ul className="mt-2 flex flex-col gap-1.5">
                      {r.products.map((p) => (
                        <li key={p.mentioned_as} className="flex flex-wrap items-baseline gap-2 text-[0.8rem]">
                          <Badge tone={SENTIMENT_TONES[r.sentiment] ?? 'neutral'}>
                            {p.product || p.mentioned_as}
                          </Badge>
                          <span className="text-muted">“{p.words}”</span>
                          {p.sku ? <span className="font-mono text-[0.7rem] text-muted">{p.sku}</span> : null}
                        </li>
                      ))}
                    </ul>
                  ) : null}
                  {r.tags?.length ? (
                    <p className="mt-2 text-[0.72rem] text-muted">tags: {r.tags.join(', ')}</p>
                  ) : null}
                  {r.analysis_status === 'failed' && r.analysis_error ? (
                    <p className="mt-2 text-[0.72rem] text-rouge">{r.analysis_error}</p>
                  ) : null}
                </li>
              ))}
            </ul>
          )}
        </BentoCard>
      </BentoGrid>
    </>
  );
}

function AccountsPanel({ loading, error, rows, selected, setSelected, detail, failed, form, setForm, add, reload }) {
  return (
    <>
      <Card as="form" onSubmit={add} className="p-0">
        <CardHeader>
          <CardTitle>Add a customer</CardTitle>
          <Button type="submit" size="sm" disabled={!phoneOk(form.phone)}>
            <Plus className="size-3.5" aria-hidden />
            Save
          </Button>
        </CardHeader>
        <div className="grid gap-3 px-5 py-4 sm:grid-cols-3">
          <Field label="Mobile number" htmlFor="customer_phone" hint="Compulsory. This is what finds the account at the counter.">
            <Input id="customer_phone" name="customer_phone" type="tel" inputMode="numeric" placeholder="7 to 15 digits"
              required value={form.phone}
              onChange={(e) => setForm({ ...form, phone: e.target.value })} />
          </Field>
          <Field label="Name (optional)" htmlFor="customer_name" hint="With no name, the number is the label.">
            <Input id="customer_name" name="customer_name" placeholder="Full name" value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })} />
          </Field>
          <Field label="Email" htmlFor="customer_email">
            <Input id="customer_email" name="customer_email" type="email" placeholder="Optional" value={form.email}
              onChange={(e) => setForm({ ...form, email: e.target.value })} />
          </Field>
        </div>
        {failed ? <div className="px-5 pb-4"><Alert tone="error" title="Could not save">{failed}</Alert></div> : null}
      </Card>

      {error ? <Alert tone="error" title="Could not load customers">{error}</Alert> : null}

      <BentoGrid>
        <BentoCard span={7} className="overflow-hidden p-0">
          <CardHeader>
            <CardTitle>Accounts</CardTitle>
            <span className="text-[0.78rem] text-muted">Pick a row to see orders</span>
          </CardHeader>
          {loading && !rows.length ? (
            <div className="p-5"><SkeletonRows rows={7} /></div>
          ) : rows.length === 0 ? (
            <div className="p-5">
              <EmptyState icon={Users} title="No customers match" description="Clear the search or add an account above." />
            </div>
          ) : (
            <TableScroll maxHeight="calc(100vh - 380px)">
              <Table minWidth={460}>
                <THead>
                  <TR>
                    <TH>Customer</TH>
                    <TH num>Orders</TH>
                    <TH num>Revenue</TH>
                    <TH>Last order</TH>
                  </TR>
                </THead>
                <TBody>
                  {rows.map((c) => (
                    <TR
                      key={c.id}
                      onClick={() => setSelected(c.id)}
                      className={selected === c.id ? 'bg-roast/8' : 'cursor-pointer'}
                    >
                      <TD>
                        <div className="font-medium">{c.display}</div>
                        {c.name ? <div className="text-[0.75rem] text-muted">{c.phone}</div> : null}
                      </TD>
                      <TD num>{c.orders}</TD>
                      <TD num className="font-semibold tabular-nums text-ink">{money(c.revenue)}</TD>
                      <TD className="text-muted">{c.last_order_at ? day(c.last_order_at) : '—'}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </TableScroll>
          )}
        </BentoCard>

        <BentoCard span={5} className="p-0">
          <CardHeader>
            <CardTitle>{detail ? detail.display : 'Customer detail'}</CardTitle>
            {detail ? (
              <span className="flex items-center gap-3 text-[0.76rem] text-muted">
                {detail.phone ? <span className="inline-flex items-center gap-1"><Phone className="size-3.5" aria-hidden />{detail.phone}</span> : null}
                {detail.email ? <span className="inline-flex items-center gap-1"><Mail className="size-3.5" aria-hidden />{detail.email}</span> : null}
              </span>
            ) : null}
          </CardHeader>
          {!detail ? (
            <CardContent>
              <EmptyState
                icon={Users}
                title="Nothing selected"
                description="Choose a customer on the left to see their order history and what they still owe."
              />
            </CardContent>
          ) : (
            <>
              <div className="grid grid-cols-3 gap-3 px-5 py-4">
                {[
                  { label: 'Orders', value: detail.stats.orders },
                  { label: 'Revenue', value: money(detail.stats.revenue) },
                  { label: 'Owes', value: money(detail.stats.outstanding), danger: detail.stats.outstanding > 0 },
                ].map((s) => (
                  <div key={s.label} className="rounded-[var(--ob-radius-md)] bg-surface-2/80 px-3 py-2.5">
                    <div className="text-[0.64rem] uppercase tracking-[0.11em] text-muted">{s.label}</div>
                    <div className={`mt-1 font-display text-[1.05rem] ${s.danger ? 'text-rouge' : ''}`}>{s.value}</div>
                  </div>
                ))}
              </div>
              <TableScroll maxHeight="300px">
                <Table minWidth={340}>
                  <THead>
                    <TR>
                      <TH>Order</TH>
                      <TH>When</TH>
                      <TH num>Total</TH>
                      <TH>Status</TH>
                    </TR>
                  </THead>
                  <TBody>
                    {detail.orders.map((o) => (
                      <TR key={o.id}>
                        <TD>
                          <Link className="font-semibold text-leaf underline-offset-4 hover:underline" to={`/orders/${o.id}`}>
                            {o.order_no}
                          </Link>
                        </TD>
                        <TD className="whitespace-nowrap text-muted">{day(o.created_at)}</TD>
                        <TD num>{money(o.total)}</TD>
                        <TD><StatusBadge status={o.status} /></TD>
                      </TR>
                    ))}
                    {!detail.orders.length ? (
                      <TR><TD colSpan={4} className="py-6 text-center text-muted">No orders yet.</TD></TR>
                    ) : null}
                  </TBody>
                </Table>
              </TableScroll>
            </>
          )}
        </BentoCard>
      </BentoGrid>
    </>
  );
}

export default function Customers() {
  const [tab, setTab] = useState('accounts');
  const [search, setSearch] = useState('');
  const [debounced, setDebounced] = useState('');
  const [form, setForm] = useState({ name: '', phone: '', email: '' });
  const [selected, setSelected] = useState(null);
  const [detail, setDetail] = useState(null);
  const [failed, setFailed] = useState(null);

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(search.trim()), 220);
    return () => clearTimeout(timer);
  }, [search]);

  const query = debounced ? `?q=${encodeURIComponent(debounced)}` : '';
  const { data, reload, error, loading } = useApi(`/customers${query}`);

  useEffect(() => {
    if (!selected) {
      setDetail(null);
      return undefined;
    }
    let live = true;
    api.get(`/customers/${selected}`)
      .then((d) => { if (live) setDetail(d); })
      .catch((e) => { if (live) setFailed(e.message); });
    return () => { live = false; };
  }, [selected]);

  const add = async (event) => {
    event.preventDefault();
    setFailed(null);
    try {
      await api.post('/customers', {
        phone: digitsOf(form.phone),
        name: form.name.trim() || null,
        email: form.email.trim() || null,
      });
      setForm({ name: '', phone: '', email: '' });
      reload();
    } catch (e) {
      setFailed(e.message);
    }
  };

  const rows = data ?? [];

  return (
    <Page>
      <PageHeader
        title="Customers"
        eyebrow={loading ? 'Loading…' : `${rows.length} shown`}
        subtitle="Every account is keyed on a mobile number; the name is optional. Orders placed without one stay walk-ins, which is why walk-in revenue is tracked separately in Analytics."
        actions={
          <>
            <SegmentedControl label="View" value={tab} onChange={setTab} options={TABS} />
            {tab === 'accounts' ? (
              <Input
                name="customer_search"
                placeholder="Search name or phone"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                aria-label="Search customers"
                style={{ width: 240 }}
              />
            ) : null}
          </>
        }
      />

      {tab === 'accounts' ? (
        <AccountsPanel
          loading={loading} error={error} rows={rows}
          selected={selected} setSelected={setSelected}
          detail={detail} failed={failed}
          form={form} setForm={setForm} add={add} reload={reload}
        />
      ) : (
        <ReviewsPanel customers={rows} selectedCustomer={selected} />
      )}
    </Page>
  );
}
