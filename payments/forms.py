from django import forms

from .messages import Labels
from .models import Profile


class ProfileForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = ["display_name"]
        labels = {"display_name": Labels.DISPLAY_NAME}


class StatisticsProfileField(forms.ModelChoiceField):
    def label_from_instance(self, profile):
        return Labels.PROFILE.format(
            role=profile.get_role_display(),
            name=profile.display_name,
            username=profile.user.username,
        )


class StatisticsFilter(forms.Form):
    profile = StatisticsProfileField(
        label=Labels.ACCOUNT,
        required=False,
        empty_label=Labels.ALL_ACCOUNTS,
        queryset=Profile.objects.select_related("user").order_by(
            "role", "display_name", "pk"
        ),
    )
