const Legend: React.FC = () => (
  <div className="flex flex-col gap-1.5 border-t border-line pt-2.5">
    <span className="font-mono text-[10px] uppercase tracking-wider text-muted">Severity</span>
    <div className="flex items-center gap-2">
      <div className="flex items-end gap-1">
        {[0.2, 0.4, 0.6, 0.8, 1].map((s) => (
          <span
            key={s}
            className="rounded-full bg-signal"
            style={{ width: 4 + s * 8, height: 4 + s * 8, opacity: 0.35 + s * 0.65 }}
          />
        ))}
      </div>
      <span className="font-mono text-[10.5px] text-muted">minor → major</span>
    </div>
  </div>
);

export default Legend;
