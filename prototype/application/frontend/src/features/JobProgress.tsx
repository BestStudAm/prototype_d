import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { api, type Job } from "../api/client";
import { Button, Loading, Problem, useAction } from "../components/ui";

const states: Record<string, string> = {
  pending: "В очереди", running: "Выполняется", completed: "Завершено",
  failed: "Ошибка", cancelled: "Отменено", retry_wait: "Ожидает повтора",
};
export function JobProgress({ id, onDone }: { id: string; onDone: (job: Job) => void }) {
  const seen = useRef("");
  const action = useAction();
  const job = useQuery({
    queryKey: ["job", id], queryFn: ({ signal }) => api<Job>(`/jobs/${id}`, { signal }),
    refetchInterval: ({ state: { data, error } }) =>
      error || (data && ["completed", "failed", "cancelled"].includes(data.status)) ? false : 800,
  });
  useEffect(() => {
    if (job.data?.status === "completed" && seen.current !== id) {
      seen.current = id;
      onDone(job.data);
    }
  }, [job.data, id, onDone]);
  if (job.isPending) return <Loading />;
  if (!job.data) return <><Problem error={job.error} /><Button onClick={() => void job.refetch()}>Проверить задачу</Button></>;
  const row = job.data;
  const operation = row.status === "failed" ? "retry" :
    ["pending", "running", "retry_wait"].includes(row.status) ? "cancel" : null;
  return <div className="job" role="status">
    <span>{states[row.status] ?? row.status} · {row.progress}%</span>
    <progress aria-label="Прогресс задачи" max={100} value={row.progress} />
    {row.error && <p className="problem">{row.error}</p>}
    {operation && <Button disabled={action.busy} onClick={() => void action.run(async () => {
      await api(`/jobs/${id}/${operation}`, { method: "POST" }); await job.refetch();
    })}>{operation === "retry" ? "Повторить" : "Отменить задачу"}</Button>}
    <Problem error={action.error} />
  </div>;
}
