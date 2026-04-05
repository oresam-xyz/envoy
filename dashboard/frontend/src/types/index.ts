export interface Overview {
  discovered: number
  applied: number
  responses: number
  interviews: number
  response_rate: number
  blocked_count: number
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
  score: number | null
  ats_type: string | null
  apply_url: string | null
  status: string
  source: string
  discovered_at: string
  posted_at: string | null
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
  disqualified: boolean
  disqualify_reason: string | null
  signals: SignalResult[]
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
  layoff_risk: 'none' | 'recent' | 'old'
  headcount_trend: string
  funding_stage: string | null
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

export interface ApplicationSummary {
  id: number
  job_id: number
  job_title: string
  company_name: string
  state: string
  adapter: string | null
  external_id: string | null
  submitted_at: string | null
}

export interface BlockedQuestion {
  id: number
  question_label: string
  field_type: string
  required: boolean
  options: { label: string; value: string }[]
  suggested_answer: string | null
  status: string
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
