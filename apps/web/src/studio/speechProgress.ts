export function speechProgress(data: {
  completed?: number; total?: number; succeeded?: number; failed?: number; silent?: number;
}) {
  let label = `口播检查完成 ${data.completed ?? 0}/${data.total ?? 0}`;
  if (data.succeeded != null) label += ` · 成功 ${data.succeeded} 条`;
  if (data.silent) label += ` · 无口播 ${data.silent} 条`;
  if (data.failed) label += ` · 失败 ${data.failed} 条`;
  return label;
}
