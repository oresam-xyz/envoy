export interface SalaryBand {
  band: string
  count: number
  avg_score?: number | null
}

export interface SalarySeries {
  currency: string
  bands: SalaryBand[]
}

export interface SalaryDistribution {
  currency: string | null
  converted: boolean
  no_salary_count: number
  // converted mode: flat bands array
  bands?: SalaryBand[]
  // fallback mode: per-currency series
  series?: SalarySeries[]
}

export interface Overview {
  discovered: number
  qualifying: number
  scored: number
  qualifying_jobs: {
    id: number
    title: string
    company_name: string
    score: number
    salary_min: number | null
    salary_max: number | null
    currency: string | null
    salary_min_converted: number | null
    salary_max_converted: number | null
    salary_converted_currency: string | null
    remote: boolean
    source: string
    role_type: string | null
  }[]
  applied: number
  responses: number
  interviews: number
  offers: number
  rejections: number
  response_rate: number
  blocked_count: number
  needs_attention: number
  review_count: number
  // market intelligence panels
  funnel_over_time: { week: string; discovered: number; applied: number }[]
  by_source: { source: string; total: number; qualifying: number; pct: number }[]
  by_role_type: { role_type: string; count: number; avg_score: number | null }[]
  ats_distribution: { ats_type: string; count: number; pct: number }[]
  score_distribution: { band: string; count: number; pct: number }[]
  disqualifier_hit_rates: { signal: string; count: number; pct: number }[]
  score_band_stats: {
    band: string
    total_jobs: number
    applied: number
    applied_pct: number
    responses: number
    response_pct: number
  }[]
  salary_distribution: SalaryDistribution | null
  by_domain: { domain: string; count: number }[]
  skills_gap: { skill: string; count: number; in_profile: boolean }[]
}

export interface JobSummary {
  id: number
  title: string
  company_name: string
  company_id: number | null
  location: string | null
  remote: boolean
  salary_min: number | null
  salary_max: number | null
  currency: string | null
  salary_min_converted: number | null
  salary_max_converted: number | null
  salary_converted_currency: string | null
  score: number | null
  ats_type: string | null
  apply_url: string | null
  status: string
  source: string
  discovered_at: string
  posted_at: string | null
  role_type: string
  day_rate: number | null
  email_status: string | null
  submitted_at: string | null
}

export interface SignalResult {
  name: string
  value: number | null
  weight: number
  contributed: boolean
  note: string | null
}

export interface ScoreBreakdown {
  company_score: number | null
  job_score: number | null
  final_score: number | null
  fit_score: number | null
  interview_score: number | null
  interview_weight: number | null
  fit_reasoning: string | null
  status: string
  disqualify_reason: string | null
  signals: SignalResult[]
  llm_reasoning: string | null
}

export interface QualityGrade {
  passed: boolean
  attempts: number
  violation: string | null
}

export interface QualityGrades {
  summary?: QualityGrade
  cover_letter?: QualityGrade
}

export interface RiskSignal {
  label: string
  valence: 'positive' | 'negative' | 'neutral'
  severity: 'high' | 'medium' | 'low'
  date: string
  confidence: number
  source?: string
}

export interface Company {
  id: number
  name: string
  domain: string | null
  glassdoor_rating: number | null
  glassdoor_ceo_approval: number | null
  glassdoor_review_count: number | null
  blind_rating: number | null
  blind_sentiment_summary: string | null
  layoff_flag: boolean
  layoff_date: string | null
  layoff_size: number | null
  headcount_trend: string
  funding_stage: string | null
  risk_signals: RiskSignal[] | null
  total_raised: number | null
  last_funding_date: string | null
  eng_salary_p25: number | null
  eng_salary_p50: number | null
  eng_salary_p75: number | null
  equity_typical: string | null
  bonus_typical: string | null
  industry: string | null
  size_band: string | null
  headquarters: string | null
  founded_year: number | null
  description: string | null
  interview_difficulty: string | null
  interview_experience: string | null
  recruiter_name: string | null
  recruiter_email: string | null
  recruiter_linkedin: string | null
  company_match_score: number | null
  blacklisted: boolean
  previously_applied: boolean
  previous_application_outcome: string | null
  last_refreshed: string | null
  company_type?: 'board' | 'outreach' | 'seeded' | null
  job_count?: number
  jobs?: JobRef[]
}

export interface JobRef {
  id: number
  title: string
  score: number | null
  status: string
}

export interface JobDetail extends JobSummary {
  url: string | null
  description: string | null
  score_breakdown: ScoreBreakdown | null
  company: Company | null
  application: ApplicationRef | null
}

export interface ApplicationRef {
  id: number
  state: string
  external_id: string | null
  submitted_at: string | null
  adapter: string | null
}

export interface SubmittedAnswer {
  name: string
  value: string | number | string[]
  source: string
  confidence: number
}

export interface ApplicationDetail extends ApplicationSummary {
  apply_url: string | null
  cover_letter: string | null
  submitted_answers: SubmittedAnswer[] | null
  tailored_cv: Record<string, unknown> | null
  quality_grades: QualityGrades | null
}

export interface EmailLog {
  id: number
  message_id: string
  application_id: number | null
  job_title: string | null
  company_name: string | null
  received_at: string
  sender: string
  subject: string
  body_snippet: string
  category: string
  actioned: boolean
}

export interface InterviewRound {
  id: number
  application_id: number
  round_number: number
  interview_type: string | null    // recruiter_screen | phone_screen | technical | behavioral | panel | final | other
  scheduled_at: string | null
  interviewer_name: string | null
  interviewer_role: string | null
  status: string                   // scheduled | completed | cancelled
  outcome: string | null           // pending | pass | fail | hold
  feedback: string | null
  created_at: string
  updated_at: string
}

export interface ApplicationSummary {
  id: number
  job_id: number
  job_title: string
  company_name: string
  state: string
  adapter: string | null
  external_id: string | null
  submitted_at: string | null
  email_status: string | null
  last_email_at: string | null
}

export interface BlockedQuestion {
  id: number
  question_label: string
  field_type: string
  required: boolean
  options: { label: string; value: string }[]
  suggested_answer: string | null
  status: string
  reasoning: string | null
}

export interface BlockedApplication {
  id: number
  job_title: string
  company_name: string
  blocked_questions: BlockedQuestion[]
}

export interface PagedResponse<T> {
  total: number
  page: number
  items: T[]
}

export interface CandidateProfile {
  first_name: string
  last_name: string
  preferred_name?: string | null
  email: string
  phone?: string | null
  city?: string | null
  country?: string | null
  work_authorizations?: string[]
  requires_sponsorship?: boolean
  roles?: string[]
  remote_ok?: boolean
  locations?: string[]
  salary_floor?: number | null
  salary_currency?: string | null
  skills?: string[]
  current_company?: string | null
  current_title?: string | null
  currently_employed?: boolean
  years_of_experience?: number | null
  notice_period?: string | null
  languages?: string[]
  linkedin_url?: string | null
  github_url?: string | null
  portfolio_url?: string | null
  resume_path?: string | null
  photo_path?: string | null
  national_id?: string | null
  gender_identity?: string | null
  ethnicity?: string[] | null
  veteran_status?: string | null
  disability_status?: string | null
  // Contract preferences
  role_types?: string[]
  contracting_ok?: boolean
  preferred_day_rate?: number | null
  day_rate_currency?: string | null
  ir35_preference?: string | null
  // Free-text role description — source of truth for job preferences
  role_description?: string | null
}

export interface PortfolioItem {
  id?: number
  title: string
  description?: string | null   // short CV-facing description (generated from readme or GitLab API field)
  readme?: string | null        // full README content (detail view only, not in CV)
  tech_stack?: string[]
  url?: string | null
  role?: string | null
  start_date?: string | null
  end_date?: string | null
  favorite?: boolean
  display_order?: number
}

export interface ScoringWeights {
  stability: number
  culture: number
  compensation: number
  funding: number
  salary: number
  recency: number
  remote: number
  rate_vs_market: number
  contract_length_score: number
  extension_likelihood: number
  ir35_penalty: number
  client_type: number
  interview_weight: number
}

export interface ReviewItem {
  id: number
  type: 'outreach_draft' | 'inbound_reply' | 'interview_slot' | 'session_expired' | 'system_alert' | 'collab_review'
  entity_id: number | null
  entity_table: string | null
  payload_original: Record<string, unknown>
  payload_edited: Record<string, unknown> | null
  reason: string | null
  confidence: number | null
  status: 'pending' | 'approved' | 'rejected'
  created_at: string
  resolved_at: string | null
}

export interface PendingApprovalApp {
  id: number
  job_id: number
  job_title: string
  company_name: string
  ats_type: string | null
  apply_url: string | null
}

export interface UnknownAtsApp {
  id: number
  job_id: number
  job_title: string
  company_name: string
  apply_url: string
  score: number
  redirect_domain: string | null
}

export type QueueItemKind =
  | 'outreach_draft'   // ReviewItem.type === 'outreach_draft'
  | 'inbound_reply'    // ReviewItem.type === 'inbound_reply'
  | 'interview_slot'   // ReviewItem.type === 'interview_slot'
  | 'session_expired'  // ReviewItem.type === 'session_expired'
  | 'ats_blocked'      // ReviewItem.type === 'ats_blocked'
  | 'submit_failed'    // ReviewItem.type === 'submit_failed' — max retries exceeded
  | 'blocked_app'      // BlockedApplication (state: needs_input)
  | 'pending_approval' // PendingApprovalApp (state: awaiting_approval)
  | 'attention_email'  // EmailLog (category: follow_up_needed | unknown)
  | 'unknown_ats'      // UnknownAtsApp (state: unknown_ats — CJ third-party redirect)
  | 'system_alert'     // ReviewItem.type === 'system_alert'
  | 'collab_review'    // ReviewItem.type === 'collab_review' — collaboration hand-off / scheduling

export interface QueueItem {
  key: string        // "review_1" | "blocked_5" | "approval_7" | "email_3"
  kind: QueueItemKind
  title: string      // company name / job title / email subject
  subtitle: string   // found email / sender / secondary label
  timestamp: string  // ISO — for sort order
  badge: string      // display label for the Kind column
  data: unknown      // raw source object — cast in detail panel using kind as discriminator
}

export interface DiscoverySourceOverride {
  auto_submit: boolean | null  // null = inherit global setting
  min_score: number | null     // null = inherit global setting
}

export type DiscoverySourceOverrides = {
  [K in keyof DiscoverySources]?: DiscoverySourceOverride
}

export interface DiscoverySources {
  remotive: boolean
  hn_who_is_hiring: boolean
  greenhouse: boolean
  lever: boolean
  smartrecruiters: boolean
  careerjunction: boolean
  pnet: boolean
  executive_placements: boolean
  emerge: boolean
  hire_resolve: boolean
  jobspresso: boolean
  peopleperhour: boolean
  freelancer: boolean
  twine: boolean
  truelancer: boolean
  upwork: boolean
  jobicy: boolean
  working_nomads: boolean
  arc_dev: boolean
  indeed: boolean
  hitmarker: boolean
}

export interface TargetCompany {
  id: number
  name: string
  domain: string | null
  careers_url: string | null
  ats_type: 'greenhouse' | 'lever' | 'smartrecruiters' | null
  ats_token: string | null
  enabled: boolean
  created_at: string
}

export interface EmailAlertAdapters {
  careerjunction_alert: boolean
  executiveplacements_alert: boolean
  fiverr_alert: boolean
  freelancer_alert: boolean
  twine_alert: boolean
  generic_alert: boolean
}

export interface EmailSettings {
  alert_adapters: EmailAlertAdapters
  classifier: {
    confidence_threshold: number
    llm_fallback: boolean
  }
}

export interface Settings {
  scoring: {
    company_job_blend: number
    source_auto_disable: boolean
    weights: ScoringWeights
  }
  limits: {
    max_applications_per_day: number
    min_match_score: number
    max_per_company: number
    submission_delay_min_seconds: number
    submission_delay_max_seconds: number
    auto_submit_enabled: boolean
  }
  application: {
    referral_source: string
  }
  discovery?: {
    sources: DiscoverySources
    source_overrides?: DiscoverySourceOverrides
    /** Sources whose dedicated ATS adapter supports auto-submit. */
    auto_submit_sources?: string[]
  }
  email?: EmailSettings
  github_monitor?: {
    enabled: boolean
    seed_enabled?: boolean
  }
  gitlab_monitor?: {
    enabled: boolean
  }
  outreach?: {
    enabled: boolean
  }
  llm?: {
    business_hours_suppress: boolean
    business_hours_start: number
    business_hours_end: number
    business_hours_weekdays_only: boolean
  }
}
