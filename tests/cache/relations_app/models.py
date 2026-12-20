from types import SimpleNamespace

from django.db import models


class Profile(models.Model):
    label = models.CharField(max_length=50)


class Author(models.Model):
    name = models.CharField(max_length=50)
    profile = models.OneToOneField(Profile, null=True, on_delete=models.SET_NULL)


class Tag(models.Model):
    name = models.CharField(max_length=50)


class Article(models.Model):
    title = models.CharField(max_length=50)
    author = models.ForeignKey(Author, on_delete=models.CASCADE, related_name="articles")
    tags = models.ManyToManyField(Tag, related_name="articles")
    _nova_config = SimpleNamespace(cache_enabled=True)


class Comment(models.Model):
    text = models.CharField(max_length=50)
    article = models.ForeignKey(Article, on_delete=models.CASCADE, related_name="comments")


class Publication(models.Model):
    title = models.CharField(max_length=50)
    _nova_config = SimpleNamespace(cache_enabled=True)


class Edition(Publication):
    number = models.IntegerField()


class Shelf(models.Model):
    edition = models.ForeignKey(Edition, on_delete=models.CASCADE)
    _nova_config = SimpleNamespace(cache_enabled=True)


class SignedEdition(Edition):
    shelf = models.ForeignKey(Shelf, on_delete=models.CASCADE, related_name="signed_editions")


class ProfileProxy(Profile):
    _nova_config = SimpleNamespace(cache_enabled=True)

    class Meta:
        proxy = True


class NestedProfileProxy(ProfileProxy):
    class Meta:
        proxy = True
