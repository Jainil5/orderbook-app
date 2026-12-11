import { Link } from 'react-router-dom';
import { AlertTriangle, ArrowUpRight, ReceiptText } from 'lucide-react';
import { day, money } from '../api.js';
import { useApi } from '../useApi.js';
import { Page, PageHeader } from '../components/ui/page.jsx';
import { StatCard } from '../components/ui/stat-card.jsx';
import { BentoCard, BentoGrid } from '../components/ui/bento.jsx';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card.jsx';
import { ButtonLink } from '../components/ui/button.jsx';
import { Badge, RiskBadge, StatusBadge } from '../components/ui/badge.jsx';
import { Table, TBody, TD, TH, THead, TR, TableScroll } from '../components/ui/table.jsx';
import { SkeletonRows, SkeletonStats } from '../components/ui/skeleton.jsx';
import { Alert } from '../components/ui/alert.jsx';
import { EmptyState } from '../components/ui/empty-state.jsx';
import { Bars } from '../components/charts/bars.jsx';
import { Trend, TrendFooter } from '../components/charts/trend.jsx';

/* How much of the week the projection has actually seen. */
const CONFIDENCE = { high: 'success', medium: 'gold', low: 'warning', insufficient: 'neutral' };

export default function Dashboard() {
  const { data, error } = useApi('/dashboard');
  const range = useApi('/insights?days=14');
  const ahead = useApi('/forecasts?days=7');
  const queue = useApi('/orders/risk');

  if (error) {
    return (
      <Alert tone="error" title="Could not load today">
        {error}
      </Alert>
    );
  }

  const header = (
    <PageHeader
      eyebrow={new Date().toLocaleDateString('en-IN', { weekday: 'long', day: 'numeric', month: 'long' })}
      title="Today"
      subtitle="Live figures from the orders on this machine. The only projection is the Ahead card at the bottom."
      actions={
        <>
          <ButtonLink to="/insights" variant="secondary">Analytics</ButtonLink>
          <ButtonLink to="/pos">
            <ArrowUpRight className="size-4" aria-hidden />
            Take an order
          </ButtonLink>
        </>
      }
    />
  );

  if (!data) {
    return (
      <Page>
        {header}
        <SkeletonStats count={4} />
        <SkeletonRows rows={5} />
      </Page>
    );
  }

  const t = data.today;
  const spark = (range.data?.daily ?? []).map((d) => d.revenue);
  const gradeById = Object.fromEntries((queue.data?.orders ?? []).map((r) => [r.id, r]));
  const flagged = queue.data?.flagged ?? 0;
  const future = ahead.data?.forecast;
  const unusual = ahead.data?.anomalies;

  return (
    <Page>
      {header}

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          label="Revenue"
          value={money(t.revenue)}
          numericValue={t.revenue}
          format={money}
          hint={`${t.orders} ${t.orders === 1 ? 'order' : 'orders'} · ${t.units} units`}
          spark={spark}
        />
        <StatCard
          label="Average order"
          value={money(t.aov)}
          numericValue={t.aov}
          format={money}
          hint={`${t.avg_lines_per_order} lines per order`}
        />
        <StatCard
          label="Gross profit"
          value={money(t.gross_profit)}
          numericValue={t.gross_profit}
          format={money}
          hint={`${t.margin_pct}% margin`}
        />
        <StatCard
          label="To collect"
          value={money(t.outstanding)}
          numericValue={t.outstanding}
          format={money}
          hint={`${money(t.discounts)} discounted today`}
        />
      </div>

      {data.below_cost_products.length > 0 ? (
        <Card>
          <CardHeader>
            <div className="flex items-start gap-2.5">
              <AlertTriangle className="mt-0.5 size-[1.05rem] shrink-0 text-rouge" aria-hidden />
              <div>
                <CardTitle>Priced at or below cost</CardTitle>
                <p className="mt-1 text-[0.8rem] leading-snug text-muted">
                  These sell at zero or negative margin. Fix the cost price or the selling price.
                </p>
              </div>
            </div>
            <ButtonLink to="/products" variant="secondary" size="sm">Edit catalog</ButtonLink>
          </CardHeader>
          <TableScroll>
            <Table minWidth={460}>
              <THead>
                <TR>
                  <TH>Product</TH>
                  <TH>Category</TH>
                  <TH num>Selling price</TH>
                  <TH num>Cost price</TH>
                </TR>
              </THead>
              <TBody>
                {data.below_cost_products.map((p) => (
                  <TR key={p.id}>
                    <TD>
                      <Link className="text-leaf underline-offset-4 hover:underline" to="/products">
                        {p.name}
                      </Link>
                    </TD>
                    <TD className="text-muted">{p.category}</TD>
                    <TD num>{money(p.price)}</TD>
                    <TD num className="text-rouge">{money(p.cost_price)}</TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          </TableScroll>
        </Card>
      ) : null}

      <BentoGrid>
        <BentoCard span={7} className="overflow-hidden p-0">
          <CardHeader>
            <div>
              <CardTitle>In the pipeline</CardTitle>
              <p className="mt-1 text-[0.8rem] text-muted">
                {data.open_orders.length} orders not delivered yet
                {flagged ? ` · ${flagged} past their allowance` : ''}
              </p>
            </div>
            <ButtonLink to="/orders?status=All" variant="ghost" size="sm">All orders</ButtonLink>
          </CardHeader>
          {data.open_orders.length === 0 ? (
            <CardContent>
              <EmptyState
                icon={ReceiptText}
                title="Pipeline is clear"
                description="Everything raised so far has been delivered."
              />
            </CardContent>
          ) : (
            <TableScroll maxHeight="360px">
              <Table minWidth={470}>
                <THead>
                  <TR>
                    <TH>Order</TH>
                    <TH num>Total</TH>
                    <TH num>Due</TH>
                    <TH>Status</TH>
                  </TR>
                </THead>
                <TBody>
                  {data.open_orders.map((o) => {
                    const due = Math.max(o.total - o.paid_amount, 0);
                    return (
                      <TR key={o.id}>
                        <TD>
                          <Link
                            className="font-semibold text-leaf underline-offset-4 hover:underline"
                            to={`/orders/${o.id}`}
                          >
                            {o.order_no}
                          </Link>
                        </TD>
                        <TD num>{money(o.total)}</TD>
                        <TD num className={due > 0 ? 'text-rouge' : 'text-muted'}>{money(due)}</TD>
                        <TD>
                          <div className="flex items-center gap-2">
                            <StatusBadge status={o.status} />
                            <RiskBadge level={gradeById[o.id]?.level} />
                          </div>
                        </TD>
                      </TR>
                    );
                  })}
                </TBody>
              </Table>
            </TableScroll>
          )}
        </BentoCard>

        <BentoCard span={5} className="p-0">
          <CardHeader>
            <CardTitle>Last 14 days</CardTitle>
            {range.data ? (
              <span className="text-[0.8rem] font-semibold tabular-nums text-ink">
                {money(range.data.totals.revenue)}
              </span>
            ) : null}
          </CardHeader>
          <CardContent>
            {range.data ? (
              <>
                <Trend data={range.data.daily} height={168} />
                <TrendFooter data={range.data.daily} />
                <dl className="mt-4 grid grid-cols-2 gap-3 rounded-[var(--ob-radius-md)] bg-surface-2/80 p-3">
                  <div>
                    <dt className="text-[0.66rem] uppercase tracking-[0.11em] text-muted">Revenue</dt>
                    <dd className="mt-0.5 font-display text-[1.05rem]">{money(range.data.totals.revenue)}</dd>
                  </div>
                  <div>
                    <dt className="text-[0.66rem] uppercase tracking-[0.11em] text-muted">Margin</dt>
                    <dd className="mt-0.5 font-display text-[1.05rem]">{range.data.totals.margin_pct}%</dd>
                  </div>
                </dl>
              </>
            ) : (
              <div className="py-10 text-center text-[0.84rem] text-muted">Loading trend…</div>
            )}
          </CardContent>
          <div className="border-t border-line px-5 py-3.5">
            <ButtonLink to="/insights" variant="secondary" size="sm">Open analytics</ButtonLink>
          </div>
        </BentoCard>
      </BentoGrid>

      {future && unusual ? (
        <BentoGrid>
          <BentoCard span={7} className="p-0">
            <CardHeader>
              <div>
                <CardTitle>Ahead — next {future.days.length} days</CardTitle>
                <p className="mt-1 text-[0.8rem] text-muted">
                  {money(future.totals.revenue)} on {future.totals.orders} orders, projected from
                  {' '}{future.basis.trading_days_observed} trading days of your own history. A
                  projection, not a target.
                </p>
              </div>
              <Badge tone={CONFIDENCE[future.basis.confidence] ?? 'neutral'}>
                {future.basis.confidence} confidence
              </Badge>
            </CardHeader>
            <CardContent>
              <Bars
                rows={future.days.map((r) => ({
                  label: `${r.weekday} ${day(r.day)}`,
                  value: r.revenue,
                  sub: `${r.orders} orders · this weekday usually does ${money(r.low)}–${money(r.high)}`,
                }))}
                format={money}
                empty="Nothing has sold yet, so there is nothing to project from."
              />
              <div className="mt-4 border-t border-line pt-3">
                <div className="text-[0.66rem] uppercase tracking-[0.11em] text-muted">
                  Unusual days in the last {unusual.basis.window_days}
                </div>
                {unusual.basis.sufficient_history ? (
                  unusual.days.length ? (
                    <ul className="mt-2 flex flex-col gap-1.5">
                      {unusual.days.map((a) => (
                        <li key={a.day} className="text-[0.78rem] leading-snug text-muted">
                          <span className="font-medium text-ink">{a.weekday} {day(a.day)}</span>{' '}
                          {money(a.revenue)} against a usual {money(a.expected)} —{' '}
                          {a.direction === 'high' ? 'unusually strong' : 'unusually quiet'}
                          {a.deviation_pct === null
                            ? ''
                            : ` (${a.deviation_pct > 0 ? '+' : ''}${a.deviation_pct}%)`}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mt-2 text-[0.78rem] text-muted">
                      Nothing fell outside the ordinary spread for its weekday.
                    </p>
                  )
                ) : (
                  <p className="mt-2 text-[0.78rem] text-muted">
                    Calling a day unusual takes {unusual.basis.min_trading_days} trading days; this
                    window has {unusual.basis.trading_days}.
                  </p>
                )}
              </div>
            </CardContent>
          </BentoCard>

          <BentoCard span={5} className="p-0">
            <CardHeader>
              <div>
                <CardTitle>Prep list</CardTitle>
                <p className="mt-1 text-[0.8rem] text-muted">
                  Units each line is expected to sell in the next {future.days.length} days, from
                  how fast it moved in the last {ahead.data.recent_days} days.
                </p>
              </div>
            </CardHeader>
            <CardContent>
              <Bars
                rows={ahead.data.prep.map((r) => ({
                  label: r.product,
                  value: r.expected_units,
                  sub: r.trend_pct === null
                    ? `new in the last ${ahead.data.recent_days} days`
                    : `${r.trend_pct > 0 ? '▲' : r.trend_pct < 0 ? '▼' : '■'} ${Math.abs(r.trend_pct)}% against the stretch before`,
                }))}
                format={(v) => `${v} units`}
                empty="Nothing has sold yet, so there is nothing to prep for."
              />
            </CardContent>
          </BentoCard>
        </BentoGrid>
      ) : (
        <Card className="px-5 py-4 text-[0.8rem] text-muted">
          {ahead.error ? 'Projection unavailable.' : 'Projecting the coming week…'}
        </Card>
      )}
    </Page>
  );
}
