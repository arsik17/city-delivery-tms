from django.http import HttpResponse
from django.utils.cache import add_never_cache_headers

POLICY = "; ".join(
    [
        "default-src 'self'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
        "object-src 'none'",
    ]
)


def browser_protection(get_response):
    """Lets the browser load only our own files and keep no copies of the pages."""

    def middleware(request):
        response = get_response(request)
        response["Content-Security-Policy"] = POLICY
        # after logout the back button must not show an order
        add_never_cache_headers(response)
        return response

    return middleware


def redirect_for_script(get_response):
    """Tells page.js where to go, so that it opens the page without a new history entry."""

    def middleware(request):
        response = get_response(request)
        if response.status_code != 302 or request.headers.get("X-Form") != "script":
            return response
        answer = HttpResponse(status=204, headers={"X-Location": response["Location"]})
        answer.cookies = response.cookies
        return answer

    return middleware
