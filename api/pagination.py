from rest_framework.pagination import PageNumberPagination


class RunBoardPagination(PageNumberPagination):
    """?page=2, and ?page_size= up to 200. The answer holds count, next, previous, results.

    count is the total, so a client always knows whether it has seen everything.
    """

    page_size = 50
    page_size_query_param = 'page_size'
    max_page_size = 200
