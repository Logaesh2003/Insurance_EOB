import { memo } from "react";
import {
  Bar,
  BarChart,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { formatCurrency } from "../lib/format";
import type { EOBMetrics } from "../types/api";

interface EOBChartsProps {
  metrics: EOBMetrics;
}

const DollarTooltip = ({
  active,
  payload,
}: {
  active?: boolean;
  payload?: Array<{ name?: string; value?: number; color?: string }>;
}) => {
  if (!active || !payload || payload.length === 0) return null;
  return (
    <div className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs shadow-md">
      {payload.map((entry) => (
        <div key={entry.name} className="flex items-center justify-between gap-4 py-0.5">
          <span className="flex items-center gap-1.5 text-slate-600">
            <span
              className="inline-block h-2 w-2 rounded-full"
              style={{ backgroundColor: entry.color }}
            />
            {entry.name}
          </span>
          <span className="font-semibold text-slate-900 tabular-nums">
            {formatCurrency(entry.value ?? 0)}
          </span>
        </div>
      ))}
    </div>
  );
};

function TrackerProgressBar({
  label,
  ytd,
  limit,
}: {
  label: string;
  ytd: number;
  limit: number;
}) {
  const pct = limit > 0 ? Math.min(100, Math.round((ytd / limit) * 100)) : 0;
  return (
    <div>
      <div className="flex items-baseline justify-between text-xs">
        <span className="font-medium text-slate-700">{label}</span>
        <span className="text-slate-600 tabular-nums">
          {formatCurrency(ytd)} / {formatCurrency(limit)} ({pct}%)
        </span>
      </div>
      <div className="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-slate-100">
        <div
          className="h-full rounded-full bg-indigo-600 transition-all"
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  );
}

export const EOBCharts = memo(function EOBCharts({ metrics }: EOBChartsProps) {
  const waterfallData = [
    {
      name: "Claim Allocation",
      "Network discount": Math.max(0, metrics.network_discount),
      "Plan paid": Math.max(0, metrics.insurance_paid),
      "You pay": Math.max(0, metrics.patient_responsibility),
    },
  ];

  const oopParts = [
    { name: "Deductible", value: Math.max(0, metrics.deductible_applied), color: "#D97706" },
    { name: "Copay", value: Math.max(0, metrics.copay_applied), color: "#4338CA" },
    { name: "Coinsurance", value: Math.max(0, metrics.coinsurance_applied), color: "#F59E0B" },
  ].filter((item) => item.value > 0);

  const hasTrackers =
    (metrics.deductible_ytd !== null && metrics.deductible_limit !== null) ||
    (metrics.oop_max_ytd !== null && metrics.oop_max_limit !== null);

  return (
    <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
      {/* Graph 1: Where Every Dollar Went */}
      <section className="rounded-xl border border-slate-200 bg-white p-5">
        <div className="flex items-baseline justify-between gap-2">
          <h3 className="text-sm font-semibold text-slate-900">Where every dollar went</h3>
          <span className="text-xs font-medium text-slate-500 tabular-nums">
            Total billed: {formatCurrency(metrics.total_billed)}
          </span>
        </div>

        <div className="mt-4 h-24 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={waterfallData} layout="vertical" margin={{ top: 4, right: 4, left: 4, bottom: 4 }}>
              <XAxis type="number" hide domain={[0, Math.max(metrics.total_billed, 1)]} />
              <YAxis type="category" dataKey="name" hide />
              <Tooltip content={<DollarTooltip />} cursor={{ fill: "transparent" }} />
              <Bar dataKey="Network discount" stackId="claim" fill="#10B981" radius={[6, 0, 0, 6]} barSize={32} />
              <Bar dataKey="Plan paid" stackId="claim" fill="#059669" barSize={32} />
              <Bar dataKey="You pay" stackId="claim" fill="#D97706" radius={[0, 6, 6, 0]} barSize={32} />
            </BarChart>
          </ResponsiveContainer>
        </div>

        <dl className="mt-3 grid grid-cols-3 gap-2 border-t border-slate-100 pt-3 text-xs">
          <div>
            <dt className="flex items-center gap-1.5 text-slate-500">
              <span className="h-2 w-2 rounded-full bg-emerald-500" />
              Discount
            </dt>
            <dd className="mt-0.5 font-semibold text-slate-900 tabular-nums">
              {formatCurrency(metrics.network_discount)}
            </dd>
          </div>
          <div>
            <dt className="flex items-center gap-1.5 text-slate-500">
              <span className="h-2 w-2 rounded-full bg-emerald-700" />
              Plan paid
            </dt>
            <dd className="mt-0.5 font-semibold text-slate-900 tabular-nums">
              {formatCurrency(metrics.insurance_paid)}
            </dd>
          </div>
          <div>
            <dt className="flex items-center gap-1.5 text-slate-500">
              <span className="h-2 w-2 rounded-full bg-amber-600" />
              You pay
            </dt>
            <dd className="mt-0.5 font-semibold text-amber-700 tabular-nums">
              {formatCurrency(metrics.patient_responsibility)}
            </dd>
          </div>
        </dl>
      </section>

      {/* Graph 2: Your Out-of-Pocket Breakdown */}
      <section className="rounded-xl border border-slate-200 bg-white p-5">
        <div className="flex items-baseline justify-between gap-2">
          <h3 className="text-sm font-semibold text-slate-900">Your out-of-pocket breakdown</h3>
          <span className="text-xs font-medium text-amber-700 tabular-nums">
            {formatCurrency(metrics.patient_responsibility)} owed
          </span>
        </div>

        {oopParts.length === 0 ? (
          <div className="mt-4 flex h-28 flex-col items-center justify-center rounded-lg bg-emerald-50/70 px-4 text-center">
            <span className="text-sm font-semibold text-emerald-800">
              $0.00 patient responsibility
            </span>
            <span className="mt-0.5 text-xs text-emerald-700">
              Your plan covered 100% of the allowed charges on this EOB.
            </span>
          </div>
        ) : (
          <div className="mt-2 flex flex-col items-center gap-4 sm:flex-row">
            <div className="h-28 w-28 shrink-0">
              <ResponsiveContainer width="100%" height="100%">
                <PieChart>
                  <Pie
                    data={oopParts}
                    dataKey="value"
                    nameKey="name"
                    innerRadius={28}
                    outerRadius={46}
                    paddingAngle={2}
                    strokeWidth={0}
                  >
                    {oopParts.map((entry) => (
                      <Cell key={entry.name} fill={entry.color} />
                    ))}
                  </Pie>
                  <Tooltip content={<DollarTooltip />} />
                </PieChart>
              </ResponsiveContainer>
            </div>
            <dl className="w-full space-y-2 text-xs sm:flex-1">
              {oopParts.map((part) => (
                <div key={part.name} className="flex items-center justify-between gap-2">
                  <dt className="flex items-center gap-1.5 text-slate-600">
                    <span
                      className="h-2.5 w-2.5 rounded-full"
                      style={{ backgroundColor: part.color }}
                    />
                    {part.name}
                  </dt>
                  <dd className="font-semibold text-slate-900 tabular-nums">
                    {formatCurrency(part.value)}
                  </dd>
                </div>
              ))}
            </dl>
          </div>
        )}

        {hasTrackers ? (
          <div className="mt-3 space-y-2.5 border-t border-slate-100 pt-3">
            {metrics.deductible_ytd !== null && metrics.deductible_limit !== null ? (
              <TrackerProgressBar
                label="Deductible YTD"
                ytd={metrics.deductible_ytd}
                limit={metrics.deductible_limit}
              />
            ) : null}
            {metrics.oop_max_ytd !== null && metrics.oop_max_limit !== null ? (
              <TrackerProgressBar
                label="Out-of-pocket max YTD"
                ytd={metrics.oop_max_ytd}
                limit={metrics.oop_max_limit}
              />
            ) : null}
          </div>
        ) : null}
      </section>
    </div>
  );
});
