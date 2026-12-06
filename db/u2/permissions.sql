-- Apply after the shared U1 schema using the migration owner.
-- The pre-provisioned U2 runtime role inherits the existing U1 privileges;
-- the U1 role itself gains no access to U2 data.
BEGIN;

GRANT grade_management_u1_app TO grade_management_u2_app;
GRANT SELECT (parent_account_id, student_id) ON TABLE public.guardianlink TO grade_management_u2_app;
GRANT SELECT (school_id) ON TABLE public.school TO grade_management_u2_app;
GRANT SELECT (school_id, exam_year, result) ON TABLE public.application TO grade_management_u2_app;

COMMIT;
