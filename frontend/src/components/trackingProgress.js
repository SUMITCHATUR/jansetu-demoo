export const BASE_STAGES = ['Registered', 'Assigned', 'In Progress', 'Resolved']

/**
 * Derive citizen progress-stepper state from the actual current status and status timeline.
 * Branch statuses ('Under Review', 'Reopened') never mark unreached stages as completed or active.
 */
export function getStageProgress(currentStatus, timeline = []) {
  if (!currentStatus) {
    return {
      completedStages: new Set(),
      currentStage: 'Registered',
      isBranchStatus: false,
    }
  }

  if (currentStatus === 'Under Review' || currentStatus === 'Reopened') {
    const reachedStatuses = new Set(
      Array.isArray(timeline) ? timeline.map((item) => item?.new_status).filter(Boolean) : []
    )
    const completedStages = new Set(['Registered'])
    if (reachedStatuses.has('Assigned')) {
      completedStages.add('Assigned')
    }
    if (reachedStatuses.has('In Progress')) {
      completedStages.add('In Progress')
    }
    return {
      completedStages,
      currentStage: null,
      isBranchStatus: true,
    }
  }

  const idx = BASE_STAGES.indexOf(currentStatus)
  if (idx < 0) {
    return {
      completedStages: new Set(),
      currentStage: 'Registered',
      isBranchStatus: false,
    }
  }

  if (currentStatus === 'Resolved') {
    return {
      completedStages: new Set(BASE_STAGES),
      currentStage: null,
      isBranchStatus: false,
    }
  }

  return {
    completedStages: new Set(BASE_STAGES.slice(0, idx)),
    currentStage: BASE_STAGES[idx],
    isBranchStatus: false,
  }
}
