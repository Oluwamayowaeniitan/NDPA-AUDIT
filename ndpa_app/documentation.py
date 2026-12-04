# Project author: Oluwamayowa
"""Public NDPA Audit documentation: static, allowlisted articles and navigation."""

from flask import abort, redirect, render_template, url_for

GROUPS = [{'id': 'start', 'title': 'Getting started', 'articles': [{'slug': 'overview', 'title': 'Platform overview', 'description': 'Understand modules, roles and the end-to-end audit lifecycle', 'eyebrow': 'A clear introduction to the portal'}, {'slug': 'installation', 'title': 'Install on Ubuntu', 'description': 'Deploy from GitHub with one service and an administrator password', 'eyebrow': 'Fresh server installation'}, {'slug': 'first-login', 'title': 'First login & trial', 'description': 'Set the primary administrator email and activate an eligible trial', 'eyebrow': 'Initial setup and licensing'}, {'slug': 'navigation', 'title': 'Find your way around', 'description': 'Dashboard, workspace table, avatar menu and portal navigation', 'eyebrow': 'Orientation for new users'}]}, {'id': 'workflow', 'title': 'Audit workflows', 'articles': [{'slug': 'workspaces', 'title': 'Client workspaces', 'description': 'Create, review and manage an organization’s assignment', 'eyebrow': 'Assignments and deadlines'}, {'slug': 'technical', 'title': 'Technical Audit questionnaire', 'description': 'Annex A and ISMS Clause questions, progress and exports', 'eyebrow': 'Technical questionnaire'}, {'slug': 'car', 'title': 'Compliance Audit Returns', 'description': 'CAR parts, response types, completion and exports', 'eyebrow': 'NDPC CAR module'}, {'slug': 'client-access', 'title': 'Client invitations & OTP', 'description': 'Invitation links, email verification and client access', 'eyebrow': 'Secure client entry'}, {'slug': 'client-submissions', 'title': 'Client completion & submission', 'description': 'Save progress, submit each module and review completion', 'eyebrow': 'Client workflow'}, {'slug': 'evidence', 'title': 'Supporting documents', 'description': 'Upload and remove evidence alongside Technical Audit answers', 'eyebrow': 'Evidence management'}, {'slug': 'review-reopen', 'title': 'Review, reopen & resend', 'description': 'Manage submitted questionnaires and client correspondence', 'eyebrow': 'Follow-up and corrections'}, {'slug': 'reports', 'title': 'Exports & reporting', 'description': 'Excel, Word, PDF, evidence ZIP and assignment registers', 'eyebrow': 'Download and reporting options'}]}, {'id': 'configuration', 'title': 'Configuration & administration', 'articles': [{'slug': 'smtp', 'title': 'SMTP & delivery settings', 'description': 'Set up the mail server, sender, reply-to and public URL', 'eyebrow': 'Administrator email configuration'}, {'slug': 'reminders', 'title': 'Automatic reminders', 'description': 'Schedule daily reminders in Lagos time and control sending', 'eyebrow': 'Background email scheduling'}, {'slug': 'questionnaires', 'title': 'Manage questions', 'description': 'Edit future Technical Audit and CAR questionnaire templates', 'eyebrow': 'Questionnaire design'}, {'slug': 'users', 'title': 'Users & permissions', 'description': 'Administrator versus scoped users, profiles and role controls', 'eyebrow': 'Access management'}, {'slug': 'appearance', 'title': 'Appearance & branding', 'description': 'Company name, portal logo and preset theme colors', 'eyebrow': 'Visual identity'}, {'slug': 'security', 'title': 'Authentication & security', 'description': 'Sessions, 2FA, email OTP and confidentiality precautions', 'eyebrow': 'Account protection'}, {'slug': 'link-security', 'title': 'Link Security', 'description': 'Review, revoke and replace client invitation links', 'eyebrow': 'Invitation lifecycle'}, {'slug': 'licensing', 'title': 'Licence & Subscription', 'description': 'Trial status, licensed capacity, expiry and paid activation', 'eyebrow': 'Entitlements and activation'}, {'slug': 'deleted', 'title': 'Deleted Items', 'description': 'Recover or permanently delete assignments', 'eyebrow': 'Deletion workflow'}]}, {'id': 'operations', 'title': 'Maintenance & help', 'articles': [{'slug': 'updates', 'title': 'Update an installation', 'description': 'Pull a stable update without overwriting customer data', 'eyebrow': 'Source maintenance'}, {'slug': 'backups', 'title': 'Backup & recovery', 'description': 'Protect database, files, secrets and installation identity', 'eyebrow': 'Recoverability'}, {'slug': 'troubleshooting', 'title': 'Troubleshooting', 'description': 'Diagnose app startup, SMTP, login and client access issues', 'eyebrow': 'Common questions and checks'}]}]

ARTICLES = [article for group in GROUPS for article in group['articles']]
BY_SLUG = {article['slug']: article for article in ARTICLES}


def register_documentation(app):
    @app.get('/documentation')
    def documentation_home():
        return render_template('documentation/home.html', groups=GROUPS,
                               articles=ARTICLES, current=None)

    @app.get('/documentation/<slug>')
    def documentation_article(slug):
        article = BY_SLUG.get(slug)
        if article is None:
            abort(404)
        position = ARTICLES.index(article)
        return render_template(
            'documentation/article.html', groups=GROUPS, articles=ARTICLES,
            current=article, position=position,
            previous=ARTICLES[position - 1] if position else None,
            next_article=ARTICLES[position + 1] if position + 1 < len(ARTICLES) else None,
        )
