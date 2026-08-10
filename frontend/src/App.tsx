import { ChangeEvent, ReactNode, useEffect, useMemo, useRef, useState } from 'react'
import {
  CartesianGrid,
  ReferenceArea,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'

const API = 'http://127.0.0.1:8000/api'
const ANALYSIS_BATCH_LIMIT = 8
const INTERVIEW_QUESTION_TARGET = 5

type Pattern = {
  updated_at?: string
  recurrence?: Array<{ cluster_id: number; label: string; months: string[]; photo_count: number }>
  time_course?: Array<{ cluster_id: number; label: string; start: string; end: string; course: string; monthly_counts: Record<string, number> }>
  negative_space?: Array<Record<string, string | number>>
  method_note?: string
}

type SkimSignal = { label: string; observation: string; evidence_photo_ids: number[] }
type SkimBriefing = {
  completed_at: string
  photos_skimmed: number
  photos_total: number
  headline: string
  signals: SkimSignal[]
  limitations: string[]
}

type ApplePhotosStatus = { available: boolean; media_count: number }
type AnnotationResult = { annotated: number; failed: number; remaining: number; error?: string | null }

type Summary = {
  photos: { total: number; annotated: number; skipped: number }
  date_range: { start: string | null; end: string | null }
  clusters: Record<string, number>
  reflections: number
  interview: { turns: number; answered: number; skipped: number; target: number; complete: boolean }
  themes: number
  location_permission: boolean
  ingest_source: 'apple_photos' | 'library' | 'selection' | null
  skim: SkimBriefing | null
  patterns: Pattern
  activities: string[]
}

type Evidence = {
  id: number
  kind: 'support' | 'contradict'
  note: string
  photo_id: number | null
  taken_at: string | null
  path: string | null
  reflection_id: number | null
  question: string | null
  answer: string | null
}

type Theme = {
  id: number
  statement: string
  tension: string | null
  confidence: 'low' | 'medium' | 'high'
  commonness_estimate: number
  model_scores: { recurrence: number; evidence_strength: number; specificity: number; distinctiveness: number; alternative_to?: number }
  is_speculative: boolean
  significance: number
  growth_meaningful: number
  is_mine: boolean
  evidence: Evidence[]
}

type ActiveQuestion = { question: string; target_cluster_id: number | null; complete: false; count: number; turns?: number }
type QuestionResponse = ActiveQuestion | { complete: true; count: number; turns?: number }
type ReflectionResult = { id: number; count: number; turns: number; answered: number; complete: boolean }

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API}${path}`, init)
  if (!response.ok) {
    const body = await response.json().catch(() => ({}))
    throw new Error(body.detail || 'Something did not finish. Please try again.')
  }
  return response.json() as Promise<T>
}

function date(value: string | null) {
  if (!value) return 'date unavailable'
  return new Intl.DateTimeFormat(undefined, { month: 'short', year: 'numeric' }).format(new Date(value))
}

function stageStatus(complete: boolean, awaiting: boolean) {
  return complete ? 'ready' : awaiting ? 'next' : 'waiting'
}

function annotationResultMessage(result: AnnotationResult) {
  const photos = (count: number) => `${count} photo${count === 1 ? '' : 's'}`
  if (result.annotated === 0) {
    if (result.failed > 0) {
      return `No photos were analyzed. Anthropic analysis failed for ${photos(result.failed)}. Check your API key and model setting, then try again; the local audit records the failed call.`
    }
    if (result.remaining > 0) return `No photos were analyzed. ${photos(result.remaining)} still await analysis. Please try again.`
    return 'There were no pending photos to analyze.'
  }

  const parts = [`Analyzed ${photos(result.annotated)}.`]
  if (result.error) parts.push(result.error)
  else if (result.failed > 0) parts.push(`${photos(result.failed)} could not be analyzed; check the local audit before retrying.`)
  if (result.remaining > 0) parts.push(`${photos(result.remaining)} remain for another batch.`)
  else parts.push('Detailed photo analysis is complete.')
  return parts.join(' ')
}

function Badge({ children, tone = 'neutral' }: { children: ReactNode; tone?: 'neutral' | 'amber' | 'plum' | 'sage' }) {
  return <span className={`badge badge-${tone}`}>{children}</span>
}

function Stat({ value, label }: { value: string | number; label: string }) {
  return <div className="stat"><strong>{value}</strong><span>{label}</span></div>
}

function EmptyMark() {
  return <div className="empty-mark" aria-hidden="true"><span /><span /><span /></div>
}

export default function App() {
  const [summary, setSummary] = useState<Summary | null>(null)
  const [themes, setThemes] = useState<Theme[]>([])
  const [selectedThemeId, setSelectedThemeId] = useState<number | null>(null)
  const [question, setQuestion] = useState<ActiveQuestion | null>(null)
  const [answer, setAnswer] = useState('')
  const [skipReason, setSkipReason] = useState('')
  const [activities, setActivities] = useState('')
  const [files, setFiles] = useState<File[]>([])
  const [photoSource, setPhotoSource] = useState<'apple_photos' | 'library' | 'selection'>('apple_photos')
  const [applePhotosCount, setApplePhotosCount] = useState<number | null>(null)
  const [useLocation, setUseLocation] = useState(false)
  const [allowThumbnailSkim, setAllowThumbnailSkim] = useState(false)
  const [showConsent, setShowConsent] = useState(false)
  const [auditText, setAuditText] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const libraryInput = useRef<HTMLInputElement | null>(null)
  const selectionInput = useRef<HTMLInputElement | null>(null)

  const refresh = async () => {
    const [nextSummary, nextThemes] = await Promise.all([api<Summary>('/summary'), api<Theme[]>('/themes')])
    setSummary(nextSummary)
    setThemes(nextThemes)
    setActivities(nextSummary.activities.join('\n'))
    if (!selectedThemeId && nextThemes[0]) setSelectedThemeId(nextThemes[0].id)
  }

  useEffect(() => { void refresh().catch(() => setNotice('The local analysis service is not running yet. Start it with make dev.')) }, [])

  const hasPhotos = Boolean(summary?.photos.total)
  const hasAnnotations = Boolean(summary?.photos.annotated)
  const hasClusters = Boolean(Object.values(summary?.clusters ?? {}).reduce((a, b) => a + b, 0))
  const hasPatterns = Boolean(summary?.patterns?.updated_at || summary?.patterns?.recurrence?.length || summary?.patterns?.negative_space?.length)
  const interviewAnswered = summary?.interview?.answered ?? summary?.reflections ?? 0
  const interviewComplete = interviewAnswered >= INTERVIEW_QUESTION_TARGET
  const questionsRemaining = Math.max(INTERVIEW_QUESTION_TARGET - interviewAnswered, 0)
  const readingsUnlocked = interviewComplete
  const selectedTheme = themes.find((theme) => theme.id === selectedThemeId) || themes[0]
  const isFullLibrarySource = photoSource === 'apple_photos' || photoSource === 'library'
  const selectedCountLabel = photoSource === 'apple_photos' ? `${applePhotosCount || 0} items in Apple Photos` : `${files.length} ${photoSource === 'library' ? 'photos from your camera-roll folder' : 'selected photos'}`
  const photosRemainingToAnalyze = Math.max((summary?.photos.total || 0) - (summary?.photos.annotated || 0), 0)
  const safeBatchSize = Math.min(ANALYSIS_BATCH_LIMIT, photosRemainingToAnalyze)

  const exploreFirst = useMemo(() => [...themes].sort((a, b) => {
    const score = (theme: Theme) => {
      const model = (theme.model_scores.recurrence + theme.model_scores.evidence_strength + theme.model_scores.specificity + theme.model_scores.distinctiveness) / 4
      const student = theme.significance * 1.8 + theme.growth_meaningful * 1.8 + (theme.is_mine ? 5 : 0)
      return student * 0.75 + model * 0.25
    }
    return score(b) - score(a)
  }), [themes])

  const run = async <T,>(name: string, action: () => Promise<T>, message: string | ((result: T) => string)) => {
    setBusy(name)
    setNotice(null)
    try {
      const result = await action()
      await refresh()
      setNotice(typeof message === 'function' ? message(result) : message)
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Something did not finish.')
    } finally {
      setBusy(null)
    }
  }

  const choosePhotos = (event: ChangeEvent<HTMLInputElement>, source: 'library' | 'selection') => {
    const selection = Array.from(event.target.files || []).filter((file) => file.type.startsWith('image/') || /\.(heic|heif)$/i.test(file.name))
    setFiles(selection)
    setPhotoSource(source)
    setAllowThumbnailSkim(false)
    if (selection.length) setShowConsent(true)
  }

  const connectApplePhotos = async () => {
    setBusy('apple-photos')
    setNotice(null)
    try {
      const status = await api<ApplePhotosStatus>('/apple-photos/status')
      setFiles([])
      setPhotoSource('apple_photos')
      setApplePhotosCount(status.media_count)
      setAllowThumbnailSkim(false)
      setShowConsent(true)
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Apple Photos could not be reached.')
    } finally {
      setBusy(null)
    }
  }

  const ingest = () => {
    let skimIssue: string | null = null
    return run('ingest', async () => {
    const form = new FormData()
    files.forEach((file) => form.append('files', file, (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name))
    form.append('use_location', String(useLocation))
    form.append('source_mode', photoSource)
    if (photoSource === 'apple_photos') await api('/apple-photos/ingest', { method: 'POST', body: form })
    else await api('/ingest', { method: 'POST', body: form })
    if ((photoSource === 'library' || photoSource === 'apple_photos') && allowThumbnailSkim) {
      try {
        await api('/stages/skim', { method: 'POST' })
      } catch (error) {
        skimIssue = error instanceof Error ? error.message : 'The thumbnail skim could not finish yet.'
      }
    }
    setFiles([])
    setShowConsent(false)
    if (libraryInput.current) libraryInput.current.value = ''
    if (selectionInput.current) selectionInput.current.value = ''
    }, () => skimIssue
      ? `Your photos were indexed locally. The thumbnail skim did not finish: ${skimIssue}`
      : (photoSource === 'library' || photoSource === 'apple_photos') && allowThumbnailSkim
        ? 'Your camera roll was indexed locally and skimmed as compact thumbnails. The feedback below is visible evidence, not a conclusion.'
        : useLocation ? 'Photos were indexed locally. Approximate city names were derived locally and no coordinates were kept.' : 'Photos were indexed locally. Location data was ignored.')
  }

  const skimCameraRoll = () => void run(
    'skim',
    () => api('/stages/skim', { method: 'POST' }),
    'Your thumbnail skim is ready. These are observable signals to consider, not conclusions about you.',
  )

  const analyzeVisibleDetails = () => {
    const path = `/stages/annotate?limit=${safeBatchSize}`
    void run(
      'annotate',
      () => api<AnnotationResult>(path, { method: 'POST' }),
      annotationResultMessage,
    )
  }

  const saveActivities = () => run('activities', () => api('/activities', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ activities: activities.split('\n') }),
  }), 'Your optional activity list is ready to compare gently with the roll.')

  const getQuestion = () => run('question', async () => {
    const next = await api<QuestionResponse>('/interview/next')
    setQuestion(next.complete ? null : next)
    setAnswer('')
    setSkipReason('')
    return next
  }, (next) => next.complete ? 'Five scenes are in your own words. Possible readings are now unlocked.' : `Question ${next.count + 1} of five is ready. You can answer or skip it.`)

  const submitAnswer = (skip = false) => run('answer', async () => {
    const saved = await api<ReflectionResult>('/interview/answer', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answer: skip ? '' : answer, skipped_reason: skip ? skipReason : null }),
    })
    setQuestion(null)
    setAnswer('')
    setSkipReason('')
    let nextReady = false
    if (!saved.complete) {
      try {
        const next = await api<QuestionResponse>('/interview/next')
        if (!next.complete) {
          setQuestion(next)
          nextReady = true
        }
      } catch {
        // The saved answer remains cached; the student can request the next question again.
      }
    }
    return { saved, nextReady }
  }, ({ saved, nextReady }) => saved.complete
    ? 'Five scenes are in your own words. You can now generate possible readings.'
    : !nextReady
      ? 'Your response was saved, but the next question could not load yet. Use “Ask the next question” to retry.'
    : skip
      ? `Skipped. It does not count toward the five answers; a different question ${saved.count + 1} is ready.`
      : `Saved. Question ${saved.count + 1} of five is ready.`)

  const updateTheme = (id: number, patch: Partial<Theme>, persist = false) => {
    setThemes((current) => current.map((theme) => theme.id === id ? { ...theme, ...patch } : theme))
    if (persist) {
      const current = themes.find((theme) => theme.id === id)
      const next = { ...current, ...patch } as Theme
      void api(`/themes/${id}/weighting`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ significance: next.significance, growth_meaningful: next.growth_meaningful, is_mine: next.is_mine }),
      }).catch((error: unknown) => setNotice(error instanceof Error ? error.message : 'Could not save your sliders.'))
    }
  }

  const deleteAll = async () => {
    if (!window.confirm('Delete all local analysis data, thumbnails, reflections, hypotheses, and the audit log? Your original photos will not be touched.')) return
    await run('delete', async () => { await api('/data', { method: 'DELETE' }); setQuestion(null); setSelectedThemeId(null) }, 'All app data and the audit log were deleted. Your original photos remain where they were.')
  }

  const viewAudit = async () => {
    setBusy('audit')
    try {
      const response = await fetch(`${API}/audit`)
      if (!response.ok) throw new Error('Could not open the local audit log.')
      setAuditText(await response.text())
    } catch (error) {
      setNotice(error instanceof Error ? error.message : 'Could not open the local audit log.')
    } finally {
      setBusy(null)
    }
  }

  return (
    <main>
      <header className="topbar">
        <a className="wordmark" href="#top" aria-label="Camera Roll Themes home"><i />camera roll <em>/</em> themes</a>
        <div className="topbar-note"><span className="local-dot" />local-only workspace</div>
        {hasPhotos && <><button className="quiet-button" onClick={() => void viewAudit()} disabled={busy === 'audit'}>View local audit</button><button className="quiet-button" onClick={() => void deleteAll()} disabled={busy === 'delete'}>Delete my local data</button></>}
      </header>

      {notice && <div className="notice" role="status"><span>✦</span>{notice}<button aria-label="Dismiss" onClick={() => setNotice(null)}>×</button></div>}

      {!hasPhotos ? (
        <section className="landing" id="top">
          <div className="landing-copy">
            <p className="eyebrow">A private reflection tool</p>
            <h1>Your camera roll keeps<br />what caught your attention.</h1>
            <p className="lede">Not an essay generator. A way to notice the small patterns, tensions, and unfinished stories you may not have named yet.</p>
            <div className="principles">
              <span>Photos = revealed preference</span><b>+</b><span>Reflections = stated preference</span>
            </div>
          </div>
          <div className="ingest-card">
            <EmptyMark />
            <h2>Choose what to explore</h2>
            <p>Connect your whole Apple Photos library, choose a photo folder, or begin with only the photos you want to share.</p>
            <input ref={(node) => { libraryInput.current = node; node?.setAttribute('webkitdirectory', '') }} className="visually-hidden" type="file" multiple onChange={(event) => choosePhotos(event, 'library')} accept="image/jpeg,image/png,image/webp,.heic,.heif" />
            <input ref={selectionInput} className="visually-hidden" type="file" multiple onChange={(event) => choosePhotos(event, 'selection')} accept="image/jpeg,image/png,image/webp,.heic,.heif" />
            <div className="source-choices">
              <button className="primary-button" disabled={busy !== null} onClick={() => void connectApplePhotos()}>{busy === 'apple-photos' ? 'Connecting to Apple Photos…' : <>Use my full Apple Photos library <span>→</span></>}</button>
              <button className="secondary-button" onClick={() => libraryInput.current?.click()}>Choose a camera-roll folder instead</button>
              <button className="secondary-button" onClick={() => selectionInput.current?.click()}>Select specific photos</button>
            </div>
            <small>Apple Photos access is local and permission-based. Full-library import stores reduced thumbnails; original Photos files stay untouched. JPG, PNG, WebP, HEIC · no account · delete anytime.</small>
          </div>
          <div className="privacy-strip">
            <span>01</span><p>Never uses facial recognition or identity matching.</p>
            <span>02</span><p>Location is optional, reduced to city level, and never leaves this computer.</p>
            <span>03</span><p>Every reading stays a hypothesis—your perspective has the final say.</p>
          </div>
        </section>
      ) : (
        <div className="workspace" id="top">
          <aside className="rail">
            <p className="eyebrow">Your process</p>
            <nav aria-label="Pipeline stages">
              <a href="#roll" className="stage-link"><span>01</span><div><b>Camera roll</b><small>{summary?.photos.total} locally indexed</small></div><Badge tone="sage">done</Badge></a>
              <a href="#patterns" className="stage-link"><span>02</span><div><b>Patterns</b><small>recurrence + absence</small></div><Badge tone={hasPatterns ? 'sage' : hasAnnotations ? 'amber' : 'neutral'}>{stageStatus(hasPatterns, hasAnnotations)}</Badge></a>
              <a href="#interview" className="stage-link"><span>03</span><div><b>Reflection</b><small>{interviewAnswered} of {INTERVIEW_QUESTION_TARGET} scenes named</small></div><Badge tone={interviewComplete ? 'sage' : hasPatterns ? 'amber' : 'neutral'}>{stageStatus(interviewComplete, hasPatterns)}</Badge></a>
              <a href="#readings" className="stage-link"><span>04</span><div><b>Readings</b><small>evidence, not verdicts</small></div><Badge tone={themes.length ? 'plum' : readingsUnlocked ? 'amber' : 'neutral'}>{stageStatus(Boolean(themes.length), readingsUnlocked)}</Badge></a>
            </nav>
            <div className="rail-footer">No identity labels.<br />No admissions score.<br />No forced ending.</div>
          </aside>

          <section className="content">
            <section className="overview" id="roll">
              <div>
                <p className="eyebrow">Camera roll / local index</p>
                <h1>The evidence you didn’t make for an audience.</h1>
                <p className="lede">These are observations from the roll—not a claim about who you are.</p>
              </div>
              <div className="stat-row">
                <Stat value={summary?.photos.total || 0} label="photos" />
                <Stat value={summary?.date_range.start ? `${date(summary.date_range.start)} – ${date(summary.date_range.end)}` : '—'} label="available range" />
                <Stat value={summary?.location_permission ? 'city-level' : 'off'} label="location" />
              </div>
            </section>

            {(summary?.ingest_source === 'library' || summary?.ingest_source === 'apple_photos') && <section className="skim-panel" id="skim">
              <div>
                <p className="eyebrow">First pass / compact thumbnails</p>
                <h2>What is visibly present in the whole roll?</h2>
                <p>A skim looks across the camera roll as small contact sheets, then returns only broad, observable signals. It does not make an identity claim or replace a closer look.</p>
              </div>
              {summary.skim ? <SkimFeedback skim={summary.skim} /> : <div className="skim-start">
                <strong>Ready for a low-cost visual skim</strong>
                <p>This sends compact thumbnail contact sheets to Anthropic—not full working photos—and uses API credit.</p>
                <button className="primary-button" disabled={busy !== null} onClick={skimCameraRoll}>{busy === 'skim' ? 'Skimming the roll…' : 'Create observable feedback →'}</button>
              </div>}
            </section>}

            <section className="stage-panel analyze-panel">
              <div>
                <p className="eyebrow">Deeper pass / only when useful</p>
                <h2>Read selected photos more closely</h2>
                <p>Detailed notes are for a time-spread subset, not an automatic full-roll expense. Each note stays strictly observable: setting, activity, objects, framing, and likely photo intent. No faces, names, emotion diagnosis, or relationship inference.</p>
              </div>
              <div className="stage-action">
                <strong>{summary?.photos.annotated || 0} / {summary?.photos.total || 0}</strong><span>photos annotated</span>
                <button className="primary-button" disabled={busy !== null || photosRemainingToAnalyze === 0} onClick={analyzeVisibleDetails}>{busy === 'annotate' ? `Analyzing up to ${safeBatchSize} photos…` : photosRemainingToAnalyze === 0 ? 'Annotation complete' : `Analyze next ${safeBatchSize} photo${safeBatchSize === 1 ? '' : 's'}`}</button>
                {photosRemainingToAnalyze > 0 && <small className="cost-note">Each batch is capped at {safeBatchSize} photos. Review the result before starting another batch; indexing itself stays local and costs nothing.</small>}
              </div>
            </section>

            <section className="stage-panel cluster-panel" id="patterns">
              <div>
                <p className="eyebrow">Stages 3 + 4</p>
                <h2>Find recurring scenes—and room around them.</h2>
                <p>Sessions, city-level repeats, and annotation-text similarity show what recurs. The app also notes gaps and one-offs carefully, without treating a missing photo as a missing experience.</p>
              </div>
              <div className="cluster-controls">
                <button className="secondary-button" disabled={busy !== null || !hasAnnotations} onClick={() => void run('cluster', () => api('/stages/cluster', { method: 'POST' }), 'Clusters are ready. You can now extract the time-course and gentle negative-space signals.')}>{busy === 'cluster' ? 'Grouping…' : hasClusters ? 'Regroup photos' : 'Group photos'}</button>
                <button className="primary-button" disabled={busy !== null || !hasClusters} onClick={() => void run('patterns', () => api('/stages/patterns', { method: 'POST' }), 'Patterns are ready to question—not conclusions to accept.')}>{busy === 'patterns' ? 'Tracing patterns…' : 'Extract patterns'}</button>
              </div>
            </section>

            <section className="activity-box">
              <div><p className="eyebrow">Optional context</p><h3>What matters in your life but may not show up in photos?</h3><p>One activity per line. This lets the tool ask about a résumé item with no photo trace—gently, never as a judgment.</p></div>
              <div><textarea value={activities} onChange={(event) => setActivities(event.target.value)} placeholder={'robotics\ncaregiving\npart-time job'} aria-label="Activities to compare with the camera roll" /><button className="text-button" disabled={busy !== null} onClick={() => void saveActivities()}>Save context →</button></div>
            </section>

            {hasPatterns && <PatternBoard patterns={summary?.patterns || {}} />}

            <section className="interview-section" id="interview">
              <div className="section-heading"><div><p className="eyebrow">Stage 5 / five scene questions</p><h2>Put the scenes in your own words.</h2></div><p>Five different lenses: scene, detail, expectation, change over time, and contradiction. You can skip any prompt; it will be replaced and never used as evidence.</p></div>
              {!question ? <div className="question-start"><span>{Math.min(interviewAnswered, INTERVIEW_QUESTION_TARGET)}<small> / {INTERVIEW_QUESTION_TARGET}</small></span><div><strong>{interviewComplete ? 'Five scenes named.' : 'Nothing abstract.'}</strong><p>{interviewComplete ? 'Your own words can now be tested against the photo evidence.' : 'Each question asks for a concrete scene or choice, and each one has a different job.'}</p></div><button className="primary-button" disabled={busy !== null || !hasPatterns || interviewComplete} onClick={() => void getQuestion()}>{busy === 'question' ? 'Finding a question…' : interviewComplete ? 'Interview complete' : 'Ask the next question'}</button></div> : <div className="question-card"><div className="question-count">QUESTION {question.count + 1} OF {INTERVIEW_QUESTION_TARGET}</div><h3>{question.question}</h3><textarea value={answer} onChange={(event) => setAnswer(event.target.value)} placeholder="Write only what feels true. A few sentences is enough." aria-label="Your reflection" /><div className="answer-actions"><button className="primary-button" disabled={!answer.trim() || busy !== null} onClick={() => void submitAnswer()}>Save reflection →</button><details><summary>Skip this question</summary><input value={skipReason} onChange={(event) => setSkipReason(event.target.value)} placeholder="Optional reason" /><button className="quiet-button" disabled={busy !== null} onClick={() => void submitAnswer(true)}>Skip and show a different question</button></details></div></div>}
            </section>

            <section className="generation-card">
              <div><p className="eyebrow">Stage 6</p><h2>Generate possible readings.</h2><p>Five scene answers unlock this step. Each reading must then cite three photos across two time periods, at least one of your reflections, and evidence that complicates it. You will see 5–8 hypotheses, never a final identity claim.</p>{!readingsUnlocked && <small className="generation-status">Answer {questionsRemaining} more scene question{questionsRemaining === 1 ? '' : 's'} to unlock possible readings.</small>}</div>
              <button className="primary-button dark-button" disabled={busy !== null || !readingsUnlocked} onClick={() => void run('themes', () => api('/stages/themes', { method: 'POST' }), 'Your evidence map is ready. Adjust the personal sliders to decide what is worth exploring first.')}>{busy === 'themes' ? 'Testing evidence…' : themes.length ? 'Regenerate readings' : readingsUnlocked ? 'Generate readings' : `${questionsRemaining} question${questionsRemaining === 1 ? '' : 's'} left`}</button>
            </section>

            {themes.length > 0 && <section className="readings-section" id="readings">
              <div className="section-heading"><div><p className="eyebrow">Hypothesis map</p><h2>One reading of your evidence is…</h2></div><p>The tension is deliberate: a distinctive reading may have thinner support. Explore the frontier; do not collapse it into one verdict.</p></div>
              <ThemeMap themes={themes} active={selectedTheme?.id ?? null} onSelect={setSelectedThemeId} />
              <div className="map-caption"><span><i className="dot plum" /> thin and distinctive <em>worth investigating</em></span><span><i className="dot amber" /> well-supported and common</span><span><i className="dot forest" /> well-supported and distinctive</span></div>
              <div className="reading-layout">
                <div className="hypothesis-list"><p className="eyebrow">Explore first / your inputs dominate</p>{exploreFirst.map((theme, index) => <button className={`hypothesis-row ${theme.id === selectedTheme?.id ? 'selected' : ''}`} key={theme.id} onClick={() => setSelectedThemeId(theme.id)}><span>0{index + 1}</span><div><strong>{theme.statement}</strong><small>{theme.is_speculative ? 'speculative reading' : `${theme.confidence} evidence confidence`}</small></div><b>→</b></button>)}</div>
                {selectedTheme && <ThemeDetail theme={selectedTheme} onChange={updateTheme} />}
              </div>
            </section>}
          </section>
        </div>
      )}

      {showConsent && <div className="modal-backdrop" role="presentation">
        <section className="consent-modal" role="dialog" aria-modal="true" aria-labelledby="consent-title">
          <button className="modal-close" aria-label="Close" onClick={() => setShowConsent(false)}>×</button>
          <p className="eyebrow">Before indexing {selectedCountLabel}</p>
          <h2 id="consent-title">May this project use photo location?</h2>
          <p>Some images may contain GPS coordinates. With your permission, the app will use an offline lookup to keep only an approximate city name. Raw coordinates are discarded immediately and never sent anywhere.</p>
          <label className="permission"><input type="checkbox" checked={useLocation} onChange={(event) => setUseLocation(event.target.checked)} /><span><strong>Yes, use approximate city-level location</strong><small>Useful for seeing places that recur. You can leave this off.</small></span></label>
          {isFullLibrarySource && <label className="permission skim-permission"><input type="checkbox" checked={allowThumbnailSkim} onChange={(event) => setAllowThumbnailSkim(event.target.checked)} /><span><strong>Yes, create a compact thumbnail skim after indexing</strong><small>Small contact sheets will be sent to Anthropic once to return broad, observable feedback. This uses API credit; it never sends original files or identifies people.</small></span></label>}
          <div className="consent-note"><b>Visual analysis notice</b><p>{isFullLibrarySource ? 'Detailed photo analysis is separate and optional. If you choose it later, a reduced working copy—not an original file—is read only for that selected photo.' : 'When you later choose detailed analysis, reduced working copies are sent directly to Anthropic for that analysis. They are not uploaded by this app to a photo cloud.'} Do not continue if you do not have permission to send these images for analysis.</p></div>
          <div className="modal-actions"><button className="quiet-button" onClick={() => setShowConsent(false)}>Choose differently</button><button className="primary-button" disabled={busy === 'ingest'} onClick={() => void ingest()}>{busy === 'ingest' ? (isFullLibrarySource && allowThumbnailSkim ? 'Indexing and skimming…' : 'Indexing locally…') : isFullLibrarySource && allowThumbnailSkim ? 'Index and skim camera roll →' : `Index ${photoSource === 'apple_photos' ? 'Apple Photos library' : photoSource === 'library' ? 'camera-roll folder' : 'selected photos'} locally →`}</button></div>
        </section>
      </div>}
      {auditText !== null && <div className="modal-backdrop" role="presentation"><section className="consent-modal audit-modal" role="dialog" aria-modal="true" aria-labelledby="audit-title"><button className="modal-close" aria-label="Close" onClick={() => setAuditText(null)}>×</button><p className="eyebrow">Local, metadata-only record</p><h2 id="audit-title">Outbound API audit</h2><p>This never contains images, GPS, file paths, prompts, annotations, or reflection answers.</p><pre>{auditText}</pre><div className="modal-actions"><span /><button className="primary-button" onClick={() => setAuditText(null)}>Close</button></div></section></div>}
    </main>
  )
}

function SkimFeedback({ skim }: { skim: SkimBriefing }) {
  return <div className="skim-feedback">
    <div className="skim-feedback-head"><Badge tone="sage">thumbnail skim complete</Badge><small>{skim.photos_skimmed} of {skim.photos_total} photos skimmed as compact contact sheets</small></div>
    <p className="skim-headline">{skim.headline}</p>
    <div className="skim-signals">
      {skim.signals.map((signal, index) => <article key={`${signal.label}-${index}`}>
        <span>{String(index + 1).padStart(2, '0')}</span><div><h3>{signal.label}</h3><p>{signal.observation}</p>{signal.evidence_photo_ids.length > 0 && <div className="skim-evidence">{signal.evidence_photo_ids.slice(0, 4).map((photoId) => <img key={photoId} src={`${API}/photos/${photoId}/thumbnail`} alt="Photo used as evidence for this visible observation" />)}</div>}</div>
      </article>)}
    </div>
    {skim.limitations.length > 0 && <details className="skim-limits"><summary>What this skim cannot tell you</summary><ul>{skim.limitations.map((limitation, index) => <li key={index}>{limitation}</li>)}</ul></details>}
  </div>
}

function PatternBoard({ patterns }: { patterns: Pattern }) {
  const recurrence = patterns.recurrence || []
  const courses = patterns.time_course || []
  const negative = patterns.negative_space || []
  return <section className="pattern-board">
    <div className="pattern-head"><p className="eyebrow">What the roll repeats</p><p>{patterns.method_note}</p></div>
    <div className="pattern-grid">
      <article><span className="pattern-no">A</span><h3>Recurrence</h3>{recurrence.length ? recurrence.slice(0, 4).map((item) => <div className="pattern-item" key={item.cluster_id}><b>{item.label}</b><small>{item.photo_count} photos · {item.months.length} distinct months</small><div className="month-bars">{item.months.map((month) => <i key={month} title={month} />)}</div></div>) : <p>Run clustering to see which visual subjects return across months.</p>}</article>
      <article><span className="pattern-no">B</span><h3>Time-course</h3>{courses.length ? courses.slice(0, 4).map((item) => <div className="pattern-item" key={item.cluster_id}><b>{item.label}</b><small>{item.start} → {item.end}</small><p>{item.course}</p></div>) : <p>A timeline needs dated, repeated photo subjects.</p>}</article>
      <article><span className="pattern-no">C</span><h3>Room around the pattern</h3>{negative.length ? negative.slice(0, 4).map((item, index) => <div className="pattern-item" key={index}><b>{item.kind === 'roll_gap' ? `${item.days}-day roll gap` : item.kind === 'activity_without_photo_trace' ? `${item.activity}: no photo trace` : `${item.subject}: one appearance`}</b><p>{item.gentle_note}</p></div>) : <p>Gaps and one-offs will appear here as questions, not judgments.</p>}</article>
    </div>
  </section>
}

function ThemeMap({ themes, active, onSelect }: { themes: Theme[]; active: number | null; onSelect: (id: number) => void }) {
  const data = themes.map((theme) => ({ ...theme, x: theme.model_scores.evidence_strength, y: theme.model_scores.distinctiveness, z: 140 }))
  return <div className="theme-map" aria-label="Theme hypothesis map. Evidence strength on x axis, distinctiveness on y axis."><ResponsiveContainer width="100%" height={380}><ScatterChart margin={{ top: 22, right: 22, bottom: 12, left: 5 }} onClick={(event: any) => { const payload = event?.activePayload?.[0]?.payload as Theme | undefined; if (payload) onSelect(payload.id) }}><CartesianGrid stroke="#ded8cd" strokeDasharray="2 5" /><XAxis type="number" dataKey="x" domain={[0.5, 5.5]} ticks={[1, 2, 3, 4, 5]} name="Evidence strength" label={{ value: 'evidence strength →', position: 'insideBottom', offset: -3, fill: '#6d6a64', fontSize: 12 }} /><YAxis type="number" dataKey="y" domain={[0.5, 5.5]} ticks={[1, 2, 3, 4, 5]} name="Distinctiveness" label={{ value: 'distinctiveness', angle: -90, position: 'insideLeft', fill: '#6d6a64', fontSize: 12 }} /><ReferenceArea x1={0.5} x2={3} y1={3} y2={5.5} fill="#e9dcf2" fillOpacity={0.55} /><ReferenceArea x1={3} x2={5.5} y1={3} y2={5.5} fill="#dce7df" fillOpacity={0.62} /><ReferenceArea x1={0.5} x2={3} y1={0.5} y2={3} fill="#f2eadb" fillOpacity={0.66} /><Tooltip cursor={{ strokeDasharray: '2 3' }} content={({ active: visible, payload }) => visible && payload?.[0] ? <div className="chart-tip"><b>{(payload[0].payload as Theme).statement}</b><span>click to inspect evidence</span></div> : null} /><Scatter data={data} fill="#3d273f" shape={(props: { cx?: number; cy?: number; payload?: Theme }) => <circle cx={props.cx} cy={props.cy} r={props.payload?.id === active ? 10 : 7} fill={props.payload?.id === active ? '#a6453c' : '#3d273f'} stroke="#fffdf7" strokeWidth="3" />} /></ScatterChart></ResponsiveContainer></div>
}

function ThemeDetail({ theme, onChange }: { theme: Theme; onChange: (id: number, patch: Partial<Theme>, persist?: boolean) => void }) {
  const support = theme.evidence.filter((item) => item.kind === 'support')
  const contradict = theme.evidence.filter((item) => item.kind === 'contradict')
  return <article className="theme-detail">
    <div className="detail-top"><div><Badge tone={theme.is_speculative ? 'plum' : 'sage'}>{theme.is_speculative ? 'speculative' : `${theme.confidence} confidence`}</Badge>{theme.model_scores.alternative_to && <Badge tone="amber">less-common rereading</Badge>}</div><a className="export-link" href={`${API}/export/${theme.id}.md`}>Export evidence map ↗</a></div>
    <p className="reading-label">One reading of your evidence is</p><h3>{theme.statement}</h3>
    {theme.tension && <div className="tension"><span>Tension held open</span><p>{theme.tension}</p></div>}
    <div className="fixed-scores"><span>Evidence strength <b>{theme.model_scores.evidence_strength}/5</b></span><span>Distinctiveness <b>{theme.model_scores.distinctiveness}/5</b></span><span>Recurrence <b>{theme.model_scores.recurrence}/5</b></span><span>Specificity <b>{theme.model_scores.specificity}/5</b></span></div>
    <div className="student-inputs"><p className="eyebrow">Your inputs / these reshape what you explore first</p><Slider label="How much does this matter to you?" value={theme.significance} onChange={(value) => onChange(theme.id, { significance: value })} onCommit={(value) => onChange(theme.id, { significance: value }, true)} /><Slider label="Does this change feel meaningful to you?" value={theme.growth_meaningful} onChange={(value) => onChange(theme.id, { growth_meaningful: value })} onCommit={(value) => onChange(theme.id, { growth_meaningful: value }, true)} /><label className="mine-toggle"><input type="checkbox" checked={theme.is_mine} onChange={(event) => onChange(theme.id, { is_mine: event.target.checked }, true)} /><span><b>This value feels like mine.</b><small>Not one I was handed or feel expected to perform.</small></span></label></div>
    <EvidenceGroup title="Why this reading is plausible" items={support} tone="support" /><EvidenceGroup title="What complicates it" items={contradict} tone="contradict" />
  </article>
}

function Slider({ label, value, onChange, onCommit }: { label: string; value: number; onChange: (value: number) => void; onCommit: (value: number) => void }) {
  return <label className="slider"><span>{label}<b>{value} / 5</b></span><input type="range" min="1" max="5" value={value} onChange={(event) => onChange(Number(event.target.value))} onMouseUp={(event) => onCommit(Number((event.target as HTMLInputElement).value))} onTouchEnd={(event) => onCommit(Number((event.target as HTMLInputElement).value))} onBlur={(event) => onCommit(Number(event.target.value))} /></label>
}

function EvidenceGroup({ title, items, tone }: { title: string; items: Evidence[]; tone: 'support' | 'contradict' }) {
  return <div className={`evidence-group ${tone}`}><h4>{title}</h4>{items.map((item) => <div className="evidence-item" key={item.id}>{item.photo_id ? <img src={`${API}/photos/${item.photo_id}/thumbnail`} alt={`Evidence photo from ${date(item.taken_at)}`} /> : <span className="reflection-icon">“</span>}<div><b>{item.photo_id ? `Photo · ${date(item.taken_at)}` : `Your reflection`}</b><p>{item.note}</p>{item.reflection_id && <small>{item.question}<br />{item.answer}</small>}</div></div>)}</div>
}
