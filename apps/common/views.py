from django.http import JsonResponse


def health_live(request):
    return JsonResponse({"status": "live"})
