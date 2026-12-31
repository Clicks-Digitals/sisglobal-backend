from django.urls import path

from .views import auth, cms, forms, manage, media, public

urlpatterns = [
    # Public website
    path("content/", public.PublishedContentView.as_view()),
    path("preview/content/", public.PreviewContentView.as_view()),
    path("forms/<slug:form>/", forms.SubmitView.as_view()),
    path("sitemap.xml", public.SitemapView.as_view()),
    path("robots.txt", public.RobotsView.as_view()),
    path("seo/head/", public.SeoHeadView.as_view()),
    # CMS sign-in
    path("auth/login/", auth.LoginView.as_view()),
    path("auth/logout/", auth.LogoutView.as_view()),
    path("auth/me/", auth.MeView.as_view()),
    path("auth/password/", auth.PasswordView.as_view()),
    path("auth/invite/", auth.InviteView.as_view()),
    # CMS editor (staff only)
    path("cms/site/", cms.SiteView.as_view()),
    path("cms/documents/<slug:key>/", cms.DocumentView.as_view()),
    path("cms/documents/<slug:key>/draft/", cms.DraftView.as_view()),
    path("cms/documents/<slug:key>/publish/", cms.PublishView.as_view()),
    path("cms/documents/<slug:key>/versions/", manage.VersionsView.as_view()),
    path("cms/versions/<int:version_id>/restore/", manage.VersionRestoreView.as_view()),
    path("cms/preview-token/", cms.PreviewTokenView.as_view()),
    # CMS management (each checks its own permission)
    path("cms/media/", media.MediaView.as_view()),
    path("cms/media/<int:asset_id>/", media.MediaDetailView.as_view()),
    path("cms/media/<int:asset_id>/replace/", media.MediaReplaceView.as_view()),
    path("cms/pages/", manage.PagesView.as_view()),
    path("cms/pages/visibility/", manage.PageVisibilityView.as_view()),
    path("cms/navigation/", manage.NavigationView.as_view()),
    path("cms/seo/", manage.SeoView.as_view()),
    path("cms/settings/", manage.SettingsView.as_view()),
    path("cms/users/", manage.UsersView.as_view()),
    path("cms/users/<int:user_id>/", manage.UserDetailView.as_view()),
    path("cms/users/<int:user_id>/link/", manage.UserLinkView.as_view()),
    path("cms/activity/", manage.ActivityView.as_view()),
    path("cms/submissions/", forms.SubmissionsView.as_view()),
    path("cms/submissions/export/", forms.SubmissionsExportView.as_view()),
    path("cms/submissions/<int:submission_id>/", forms.SubmissionDetailView.as_view()),
    path("cms/submissions/<int:submission_id>/attachment/", forms.SubmissionAttachmentView.as_view()),
]
