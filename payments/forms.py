from django import forms

from .models import Profile


class ProfileForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ["display_name"]
        labels = {"display_name": "Отображаемое имя"}


class StatisticsProfileField(forms.ModelChoiceField):
    def label_from_instance(self, profile):
        return f"{profile.get_role_display()} · {profile.display_name} ({profile.user.username})"


class StatisticsFilter(forms.Form):
    profile = StatisticsProfileField(
        label="Аккаунт", required=False, empty_label="Все аккаунты",
        queryset=Profile.objects.select_related("user").order_by("role", "display_name", "pk"),
    )
