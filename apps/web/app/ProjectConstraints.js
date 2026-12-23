export default function ProjectConstraints({project}){
  const {target_device, max_latency_ms, max_model_size_mb}=project
  return <dl className="constraints">
    <dt>Target device</dt><dd>{target_device}</dd>
    <dt>Max latency</dt><dd>{max_latency_ms==null?'No limit':`${max_latency_ms} ms`}</dd>
    <dt>Max model size</dt><dd>{max_model_size_mb==null?'No limit':`${max_model_size_mb} MB`}</dd>
  </dl>
}
