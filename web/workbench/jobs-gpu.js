/** Dashboard -> Jobs "Count GPU": update one job's GPU accounting in place. */

/** A copy of the jobs document with one job's GPU accounting set; nothing else changes. */
export function optimisticGpu(jobsData, id, countGpu) {
  const doc = jobsData && typeof jobsData === "object" ? jobsData : {};
  const next = { ...doc };
  let found = false;
  for (const key of ["side_jobs", "day_jobs"]) {
    next[key] = (Array.isArray(doc[key]) ? doc[key] : []).map((job) => {
      if (job?.id !== id) return job;
      found = true;
      return { ...job, count_gpu: countGpu };
    });
  }
  const exempt = new Set(Array.isArray(doc.gpu_exempt) ? doc.gpu_exempt : []);
  if (!found) {
    if (countGpu) exempt.delete(id);
    else exempt.add(id);
  }
  next.gpu_exempt = [...exempt].sort();
  return next;
}

/**
 * Save the toggle. The page shows the new value at once; a failed save puts the old one back.
 * The route is never touched here.
 */
export async function toggleJobGpu({ state, api, render, id, countGpu, requestError = (e) => String(e?.message || e) }) {
  if (!id) return;
  const before = state.jobsData;
  state.jobsData = optimisticGpu(before, id, countGpu);
  render();
  try {
    const res = await api.post("/workbench/jobs/toggle-gpu", { id, count_gpu: countGpu });
    if (res && typeof res === "object") state.jobsData = res;
  } catch (error) {
    state.jobsData = before;
    state.automationsError = requestError(error);
  }
  render();
}
