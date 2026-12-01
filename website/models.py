from django.db import models
from django.contrib.gis.db import models
from django.contrib.gis import geos
from stdimage.models import StdImageField
from django.utils.text import slugify
from markdown import markdown
from django.utils.safestring import mark_safe
from django.conf import settings
import bleach
from unidecode import unidecode
from django.urls import reverse
import uuid
from django.utils.translation import gettext_lazy as _
import os
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.db.models import Q, UniqueConstraint
import datetime
import requests
from django.contrib.postgres.fields import ArrayField
import xml.etree.ElementTree as ET
import zipfile
from django.contrib.gis import geos
from django.utils.dateparse import parse_date

from django.utils import timezone

# To create the sample shapefile images
#import geopandas # TEMP DEACTIVATE DURING INSTALL ON SERVER
import contextily as ctx

# For our shapefile work
from django.contrib.gis.gdal import DataSource, OGRGeometry
from django.contrib.gis.gdal.srs import (AxisOrder, CoordTransform, SpatialReference)

# Import user
from django.contrib.auth.models import User
from django.contrib.auth import get_user_model
User = get_user_model()

# This is to raise an error if the monthly email quota is being exceeded
from anymail.signals import pre_send, post_send
from anymail.exceptions import AnymailCancelSend

MONTH_CHOICES = [
    (1, _("Jan")),
    (2, _("Feb")),
    (3, _("Mar")),
    (4, _("Apr")),
    (5, _("May")),
    (6, _("Jun")),
    (7, _("Jul")),
    (8, _("Aug")),
    (9, _("Sep")),
    (10, _("Oct")),
    (11, _("Nov")),
    (12, _("Dec")),
]

class ActiveRecordManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(is_active=True)

class Language(models.Model):
    name = models.CharField(max_length=255)
    code = models.CharField(max_length=5)
    lexicon_code = models.CharField(max_length=30, help_text="Lexicon code in iNaturalist", null=True)

    def __str__(self):
        return self.name

class Color(models.Model):
    name = models.CharField(max_length=100)
    color = models.CharField(max_length=20, help_text="Color HTML code or name")

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]

class Site(models.Model):
    name = models.CharField(max_length=255)
    url = models.CharField(max_length=255)
    email = models.EmailField(null=True)
    language = models.ForeignKey(Language, on_delete=models.PROTECT)
    corridor = models.ForeignKey("Document", on_delete=models.PROTECT, null=True, blank=True, limit_choices_to={"doc_type":"CORRIDOR"}, related_name="primary_site")
    logo = StdImageField(upload_to="logos", variations={"thumbnail": (350, 350), "medium": (800, 600)}, null=True, blank=True)
    meta_data = models.JSONField(null=True, blank=True)
    vegetation_types_map = models.ForeignKey("Document", on_delete=models.PROTECT, null=True, blank=True, related_name="primary_site_vegetation")
    languages_species = models.ManyToManyField(Language, related_name="site_species")
    features = models.ManyToManyField("SpeciesFeatures", blank=True, help_text="Rank species using these automatic filters", related_name="defaults_for_site")
    colors = models.ManyToManyField(Color, blank=True, help_text="Select the colors that should be shown on the search page")

    def __str__(self):
        return self.name

    @property
    def lat(self):
        return self.meta_data["lat"]

    @property
    def lng(self):
        return self.meta_data["lng"]

class Page(models.Model):
    name = models.CharField(max_length=255, db_index=True)
    content = models.TextField(null=True, blank=True)
    content_html = models.TextField(null=True, blank=True, help_text="Auto-generated - do NOT edit")
    image = StdImageField(upload_to="pages", variations={"thumbnail": (350, 350), "medium": (800, 600), "large": (1280, 1024)}, null=True, blank=True)
    position = models.PositiveSmallIntegerField(db_index=True)
    slug = models.SlugField(max_length=255)
    site = models.ForeignKey(Site, on_delete=models.CASCADE, null=True, blank=True, related_name="pages")
    is_active = models.BooleanField(default=True, db_index=True)
    date = models.DateField(null=True, blank=True)
    meta_data = models.JSONField(null=True, blank=True, default=dict)

    objects = ActiveRecordManager()
    objects_unfiltered = models.Manager()

    class PageType(models.IntegerChoices):
        REGULAR = 1, "Regular page"
        BLOG = 2, "Blog"
        EVENT = 3, "Event"
        TARGET = 4, "Garden targets"
        FEATURES = 5, "Garden features"
        NURSERY = 6, "Nursery"
        BLURB = 7, "Blurb"
        FEATURE_GROUP = 8, "Feature group"
    page_type = models.IntegerField(choices=PageType.choices, db_index=True, default=1)

    photos = models.ManyToManyField("Photo", blank=True)

    # This is relevant for the pages that are Target Species, which 
    # can be linked to multiple specific SpeciesFeatures (e.g. "Insect Supporting Gardens" can 
    # link to Butterflies, Bees, etc)
    features = models.ManyToManyField("SpeciesFeatures", blank=True)

    # This is used for pages for nurseries, to mark which species they stock
    species = models.ManyToManyField("Species")

    # This is used to link feature pages to a descriptive page so that we know which features
    # to show on the page where the user configures the garden
    linked = models.ManyToManyField("self")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    FORMATS = (
        ("HTML", "HTML"),
        ("MARK", "Markdown"),
        ("MARK_HTML", "Markdown and HTML"),
    )
    format = models.CharField(max_length=9, choices=FORMATS)

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        # TODO
        # Yeah this can be done MUCH better, but when time allows...
        if self.page_type == 6:
            return "/nurseries/" + self.slug + "/"
        if self.page_type == 2:
            return "/blog/" + self.slug + "/"
        else:
            return "/about/" + self.slug + "/"

    def photo(self):
        if self.photos.all():
            return self.photos.all()[0]
        else:
            return None

    def get_content(self):
        # The content field is already sanitized, according to the settings (see the save() function below)
        # So when we retrieve the html content we can trust this is safe, and will mark it as such
        # We avoid using |safe in templates -- to centralize the effort to sanitize input
        if self.content:
            return mark_safe(self.content_html)
        else:
            return ""

    def score_per_species(self):
        if self.meta_data and "score_minimum_species" in self.meta_data:
            min_species = int(self.meta_data["score_minimum_species"])
            return 100/min_species
        else:
            return 0

    @property
    def inventory_last_update(self):
        """
        Returns a proper date field for automatic |date formatting in the template if set
        Only used for nurseries that have price lists
        """
        raw = self.meta_data.get("inventory_last_update")
        if not raw:
            return None
        return parse_date(raw)

    class Meta:
        ordering = ["position", "name"]

    def save(self, *args, **kwargs):
        if not self.content:
            self.content_html = None
        elif self.format == "HTML":
            # Here it wouldn't hurt to apply bleach and take out unnecessary tags
            self.content_html = self.content
        elif self.format == "MARK_HTML":
            # Here it wouldn't hurt to apply bleach and take out unnecessary tags
            self.content_html = markdown(self.content)
        elif self.format == "MARK":
            self.content_html = markdown(bleach.clean(self.content))
        if not self.slug:
            self.slug = slugify(unidecode(self.name))
        super().save(*args, **kwargs)

class Organization(models.Model):
    name = models.CharField(max_length=255, db_index=True)
    description = models.TextField(null=True, blank=True)
    logo = StdImageField(upload_to="pages", variations={"thumbnail": (350, 350), "medium": (800, 600), "large": (1280, 1024)}, delete_orphans=True)
    url = models.CharField(max_length=255, null=True, blank=True)
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="organizations")

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]

class Document(models.Model):
    name = models.CharField(max_length=255, db_index=True)
    DOC_TYPES = {
        "STEPPING_STONES": _("Existing stepping-stones"),
        "CONNECTORS": _("Corridor connectors"),
        "TRANSPORT": _("Transport"),
        "POTENTIAL": _("Possible stepping-stones"),
        "CONTEXT": _("Context"),
        "TEACHING": _("Teaching resources"),
        "LINK": _("Links"),
        "GENERAL": _("General document repository"),
        "CORRIDOR": _("Ecological corridor"),
        "SPECIES_LIST": _("Species lists"),
    }
    doc_type = models.CharField(choices=[(key, value) for key, value in DOC_TYPES.items()], db_index=True, max_length=20, default="GENERAL")
    author = models.CharField(max_length=255, null=True, blank=True)
    url = models.URLField(max_length=255, null=True, blank=True)
    description = models.TextField(null=True, blank=True)
    color = models.CharField(max_length=50, null=True, blank=True, help_text="See https://htmlcolors.com/color-names for an overview of possible color names")
    meta_data = models.JSONField(null=True, blank=True, help_text="Only to be edited if you know what this does - otherwise, please do not change")
    is_active = models.BooleanField(default=True, db_index=True)
    is_shapefile = models.BooleanField(default=True, db_index=True)
    include_in_site_analysis = models.BooleanField(default=False, db_index=True)
    site = models.ForeignKey(Site, on_delete=models.CASCADE, null=True, blank=True, related_name="documents")
    cover_image = StdImageField(upload_to="covers", variations={"thumbnail": (300, 300), "medium": (700, 700)}, delete_orphans=True, null=True)

    temp_file = models.CharField(max_length=255, null=True, blank=True)

    def __str__(self):
        return self.name

    def get_file_size(self):    
        if self.file:
            return self.file.size/1024/1024
        else:
            return None

    def get_absolute_url(self):
        if self.doc_type == "SPECIES_LIST":
            return "/species/sources/" + str(self.id) + "/"
        else:
            return "/maps/" + str(self.id) + "/"

    # Returns the opacity used for the background color in maps
    # Some layers, such as the boundary layer, should be fully 
    # transparent so we only see a border.
    @property
    def get_opacity(self):
        try:
            return self.meta_data["opacity"]
        except:
            return 0.4 # Default background color opacity in the maps

    # Shortcut to make it easier to access the properties
    @property
    def shpinfo(self):
        try:
            return self.meta_data["shapefile_info"]
        except:
            return None

    def get_gis_layer(self):
        # Here we try to get the .shp file and load it as a gdal layer
        try:
            file = self.attachments.filter(file__iendswith=".shp")
            file = file[0]
            filename = settings.MEDIA_ROOT + "/" + file.file.name
            datasource = DataSource(filename)
            return datasource[0]
        except Exception as e:
            print(str(e))
            return None

    def load_shapefile_info(self):
        layer = self.get_gis_layer()
        fields = layer.fields
        total_count = layer.num_feat
        shapefile_type = layer.geom_type.name

        if not self.meta_data:
            self.meta_data = {}

        self.meta_data["shapefile_info"] = {
            "fields": fields,
            "count": total_count,
            "type": shapefile_type,
        }

        self.save()
        return True

    def convert_shapefile(self):
        layer = self.get_gis_layer()
        fields = layer.fields
        total_count = layer.num_feat
        shapefile_type = layer.geom_type.name
        error = None

        if total_count > 1000 and not self.meta_data.get("skip_size_check"):
            error = "This file has too many objects. It needs to be verified by an administrator in order to be fully loaded into the system."
        elif "single_reference_space" in self.meta_data:
            # EXAMPLE: a shapefile containing all the water reticulation (piping) in the city
            # This is one single space, so we do not loop but instead create a single item
            # To do that, we get all the geos with get_geoms
            # (https://docs.djangoproject.com/en/3.1/ref/contrib/gis/gdal/#django.contrib.gis.gdal.Layer.get_geoms)
            # and then we loop over THOSE, and combine them, using the union function
            # (https://docs.djangoproject.com/en/3.1/ref/contrib/gis/geos/#django.contrib.gis.geos.GEOSGeometry.union)
            polygon = None
            ct = None
            if layer.srs.srid != 4326:
                # If this isn't WGS 84 then we need to convert the crs to this one
                try:
                    ct = CoordTransform(layer.srs, SpatialReference("WGS84"))
                except Exception as e:
                    error = "The following error occurred when trying to change the coordinate reference system: " + str(e)

            if not error:
                try:
                    for each in layer.get_geoms(True):
                        try:
                            if ct:
                                each.transform(ct)
                        except Exception as e:
                            error = "The following error occurred when trying to fetch the shapefile info: " + str(e)

                        if not polygon:
                            polygon = each
                        else:
                            try:
                                polygon = polygon.union(each)
                            except Exception as e:
                                error = "The following error occurred when trying to merge geometries: " + str(e)
                except Exception as e:
                    error = "The following error occurred when trying to get all the geometries: " + str(e)

            if not error:

                if shapefile_type == "Point25D" or shapefile_type == "LineString25D" or shapefile_type == "Polygon25D":
                    # This type has a "Z" geometry which needs to be changed to a 2-dimensional geometry
                    # See also https://stackoverflow.com/questions/35851577/strip-z-dimension-on-geodjango-force-2d-geometry
                    get_clone = polygon.clone()
                    polygon.coord_dim = 2
                    polygon = get_clone

                if polygon.hasz:
                    # Oddly enough the code above does not always work. Not yet sure why. I have had lines that were combined,
                    # into a multilinestring, and it seems like it is not possible (for Django?) to remove 3D from this
                    # kind of object. So we simply do another check to see if it 'has z'. BTW we can likely use hasz
                    # instead of shapefile_type == point25d etc but I only now learned about it. Something for later.
                    # https://docs.djangoproject.com/en/3.1/ref/contrib/gis/geos/#django.contrib.gis.geos.GEOSGeometry.hasz
                    error = "This shapefile includes data in 3D. We only store shapefiles with 2D data. Please remove the elevation data (Z coordinates). This can be done, for instance, using QGIS: https://docs.qgis.org/testing/en/docs/user_manual/processing_algs/qgis/vectorgeometry.html#drop-m-z-values"
                else:
                    space = ReferenceSpace.objects.create(
                        name = self.name,
                        geometry = polygon,
                        source = self,
                    )
        elif "group_spaces_by_name" in self.meta_data:
            # EXAMPLE: a shapefile containing land use data, in which there are many polygons indicating
            # a few different types (e.g. BUILT ENVIRONMENT, LAKES, AGRICULTURE). These should be saved
            # as individual reference spaces (so we can differentiate them), grouped by their name
            spaces = {}
            for each in layer:

                try:
                    if shapefile_type == "Point25D" or shapefile_type == "LineString25D" or shapefile_type == "Polygon25D":
                        # This type has a "Z" geometry which needs to be changed to a 2-dimensional geometry
                        # See also https://stackoverflow.com/questions/35851577/strip-z-dimension-on-geodjango-force-2d-geometry
                        get_clone = each.geom.clone()
                        get_clone.coord_dim = 2
                        geo = get_clone
                    else:
                        geo = each.geom
                except Exception as e:
                    error = "The following error occurred when trying to prepare the shapefile element: " + str(e)

                # We use WGS 84 (4326) as coordinate reference system, so we gotta convert to that
                # if it uses something else
                if layer.srs.srid != 4326:
                    try:
                        ct = CoordTransform(layer.srs, SpatialReference("WGS84"))
                        geo.transform(ct)
                    except Exception as e:
                        error = "The following error occurred when trying to change the coordinate reference system: " + str(e)

                name = each.get(self.meta_data["columns"]["name"])
                if not name:
                    name = _("Unnamed")

                # So what we do here is to check if this particular field (based on the name) already exists
                # If not, we create a new space in our dictionary with the geometry of this one.
                if name not in spaces:
                    spaces[name] = geo
                else:
                    # However, if it already exists then we use the union function to merge the geometry of this space
                    # with the existing info
                    try:
                        s = spaces[name]
                        spaces[name] = s.union(geo)
                    except Exception as e:
                        error = "The following error occurred when trying to merge geometries: " + str(e)

            if not error:
                for name,geo in spaces.items():
                    ReferenceSpace.objects.create(
                        name = name,
                        geometry = geo.wkt,
                        source = self,
                    )
        else:
            count = 0
            for each in layer:
                count += 1
                meta_data = {}

                # We'll get all the properties and we store this in the meta data of the new object
                for f in fields:
                    # We can't save datetime objects in json, so if it's a datetime then we convert to string
                    if f in self.meta_data["columns"]["import"]:
                        meta_data[f] = str(each.get(f)) if isinstance(each.get(f), datetime.date) else each.get(f)

                name = each.get(self.meta_data["columns"]["name"])

                try:
                    if shapefile_type == "Point25D" or shapefile_type == "LineString25D" or shapefile_type == "Polygon25D":
                        # This type has a "Z" geometry which needs to be changed to a 2-dimensional geometry
                        # See also https://stackoverflow.com/questions/35851577/strip-z-dimension-on-geodjango-force-2d-geometry
                        get_clone = each.geom.clone()
                        get_clone.coord_dim = 2
                        geo = get_clone
                    else:
                        geo = each.geom
                except Exception as e:
                    error = "The following error occurred when trying to obtain the shapefile geometry: " + str(e)

                # We use WGS 84 (4326) as coordinate reference system, so we gotta convert to that
                # if it uses something else
                if layer.srs.srid != 4326:
                    try:
                        ct = CoordTransform(layer.srs, SpatialReference("WGS84"))
                        geo.transform(ct)
                    except Exception as e:
                        error = "The following error occurred when trying to convert the coordinate reference system to WGS84: " + str(e)

                if not error:
                    geo = geo.wkt
                    space = ReferenceSpace.objects.create(
                        name = name,
                        geometry = geo,
                        source = self,
                        meta_data = {"features": meta_data},
                    )

        self.meta_data["processing_date"] = str(timezone.now())
        if error:
            self.meta_data["processing_error"] = error
        else:
            self.meta_data["processed"] = True
            self.meta_data.pop("processing_error", None)

        self.save()

        return True

    def create_shapefile_plot(self):
        success = False
        if not self.meta_data:
            self.meta_data = {}
        try:
            files = self.attachments.filter(Q(file__iendswith=".shp")|Q(file__iendswith=".shx")|Q(file__iendswith=".dbf")|Q(file__iendswith=".prj"))
            if files.count() < 4:
                self.meta_data["shapefile_plot_error"] = "No shapefile found! Make sure all required files are uploaded (.shp, .shx, .dbf, .prj)."
            elif files.count() > 4:
                self.meta_data["shapefile_plot_error"] = "Too many files found! Make sure one file is uploaded for all four required types (.shp, .shx, .dbf, .prj)."
            else:
                file = files.filter(file__iendswith=".shp")
                if not file:
                    self.meta_data["shapefile_plot_error"] = "No shapefile (.shp) found!"
                else:
                    file = file[0]
                    filename = settings.MEDIA_ROOT + "/" + file.file.name
                    df = geopandas.read_file(filename)
                    df = df.to_crs(epsg=3857)
                    ax = df.plot(alpha=0.5, edgecolor="k")
                    ctx.add_basemap(ax)
                    fig = ax.get_figure()
                    output = f"plots/{self.id}.png" 
                    fig.savefig(settings.MEDIA_ROOT + "/" + output)
                    self.meta_data["shapefile_plot"] = output
                    self.meta_data.pop("shapefile_plot_error", None)
                    success = True
            self.save()
        except Exception as e:
            self.meta_data["shapefile_plot_error"] = str(e)
            self.save()
        return True if success else False

class Attachment(models.Model):
    file = models.FileField(upload_to="files")
    attached_to = models.ForeignKey("Document", on_delete=models.CASCADE, related_name="attachments")

    def __str__(self):
        return os.path.basename(self.file.name)

    def extension(self):
        filename = self.file.name
        return filename.split(".")[-1]

    def get_icon(self):
        filename = self.file.name
        if filename.endswith(".dbf"):
            icon = "file-excel"
        elif filename.endswith(".shp"):
            icon = "layer-group"
        elif filename.endswith(".prj"):
            icon = "globe"
        elif filename.endswith("."):
            icon = "database"
        else:
            icon = "file"
        return icon

@receiver(post_delete, sender=Attachment)
def delete_file_on_model_delete(sender, instance, **kwargs):
    if os.path.isfile(instance.file.path):
        os.remove(instance.file.path)

class ReferenceSpace(models.Model):
    name = models.CharField(max_length=255, db_index=True, null=True)
    description = models.TextField(null=True, blank=True)
    geometry = models.GeometryField(null=True, blank=True)
    source = models.ForeignKey(Document, on_delete=models.CASCADE, null=True, blank=True, related_name="spaces")
    meta_data = models.JSONField(null=True, blank=True)

    def __str__(self):
        return self.name if self.name else str(_("Unnamed object"))

    def get_absolute_url(self):
        if hasattr(self, "garden"):
            return f"/gardens/{self.id}/"
        else:
            return f"/space/{self.id}/"

    @property
    def get_lat(self):
        try:
            return self.geometry.centroid[1]
        except:
            return None

    @property
    def photo(self):
        if self.photos.all():
            return self.photos.all()[0]
        else:
            return None

    @property
    def thumbnail(self):
        if self.photos.all():
            return self.photos.all()[0].thumbnail
        else:
            return settings.MEDIA_URL + "placeholder.png"

    @property
    def get_lng(self):
        try:
            return self.geometry.centroid[0]
        except:
            return None

    def get_vegetation_type(self):
        v = VegetationType.objects.filter(spaces=self)
        return v[0] if v else None

    @property
    def suburb(self):
        if not self.geometry:
            return None
        suburb = ReferenceSpace.objects.filter(source_id=334434, geometry__intersects=self.geometry)
        if suburb:
            return suburb[0].name.title()
        else:
            return None
    
    def get_popup(self):
        content = f"<h4>{self.name}</h4>"
        if self.photo:
            content = content + f"<a class='d-block' href='{self.get_absolute_url()}'><img alt='{self.name}' src='{self.photo.image.thumbnail.url}' /></a><hr>"
        content = content + f"<a href='{self.get_absolute_url()}'>View details</a>"
        return mark_safe(content)

    class Meta:
        ordering = ["name"]

class Garden(ReferenceSpace):
    is_active = models.BooleanField(default=True, db_index=True)
    is_user_created = models.BooleanField(default=False, db_index=True)
    original = models.JSONField(null=True, blank=True)
    site = models.ForeignKey(Site, on_delete=models.CASCADE)
    progress = models.JSONField(default=dict, blank=True) #created, location, features, plants, requirements, profile, photos, joined

    contact_name = models.CharField(max_length=255, null=True)
    contact_phone = models.CharField(max_length=255, null=True)
    contact_email = models.CharField(max_length=255, null=True)

    class PhaseStatus(models.IntegerChoices):
        PENDING = 1, _("Pending")
        IN_PROGRESS = 2, _("In progress")
        COMPLETED = 3, _("Completed")

    phase_assessment = models.IntegerField(_("Initial ecological and social assessment"), choices=PhaseStatus.choices, db_index=True, null=True)
    phase_alienremoval = models.IntegerField(_("Alien removal"), choices=PhaseStatus.choices, db_index=True, null=True)
    phase_landscaping = models.IntegerField(_("Landscaping"), choices=PhaseStatus.choices, db_index=True, null=True)
    phase_pioneers = models.IntegerField(_("Planting of pioneer species"), choices=PhaseStatus.choices, db_index=True, null=True)
    phase_birdsinsects = models.IntegerField(_("Planting of bird and insect species"), choices=PhaseStatus.choices, db_index=True, null=True)
    phase_specialists = models.IntegerField(_("Planting of specialist species"), choices=PhaseStatus.choices, db_index=True, null=True)
    phase_placemaking = models.IntegerField(_("Placemaking"), choices=PhaseStatus.choices, db_index=True, null=True)

    organizations = models.ManyToManyField(Organization, blank=True)
    vegetation_type = models.ForeignKey("VegetationType", on_delete=models.CASCADE, null=True, blank=True, related_name="gardens")
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, null=True, blank=True)
    location_file = models.FileField(upload_to="gardenlocations", null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    published_at = models.DateTimeField(null=True, blank=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="gardens")
    targets = models.ManyToManyField("Page", blank=True, related_name="garden_targets", limit_choices_to={"page_type": 4})
    site_features = models.ManyToManyField("Page", blank=True, related_name="garden_site_features", limit_choices_to={"page_type": 5})

    class GardenType(models.IntegerChoices):
        PUBLIC = 1, _("Public space")
        PRIVATE = 2, _("Private garden")
        CORPORATE = 3, _("Corporate garden/space")
        BALCONY = 4, _("Balcony garden")
        OTHER = 99, _("Other")

    garden_type = models.IntegerField(choices=GardenType.choices, db_index=True, default=1)
    garden_number = models.PositiveSmallIntegerField(null=True, blank=True, help_text="This is set upon activation, always +1 from the previous garden that was activated")

    objects = ActiveRecordManager()
    objects_unfiltered = models.Manager()

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("garden", args=[self.id])

    @property
    def get_garden_number(self):
        if self.garden_number:
            n = self.garden_number
            return f"{n:03d}"
        else:
            return None

    @property
    def photo(self):
        return Photo.objects.filter(garden=self).order_by("position", "date").first()

    @property
    def completed_steps(self):
        return sum(value is True for value in (self.progress or {}).values())

    def save(self, *args, **kwargs):
        vegetation = Document.objects.get(pk=983172)
        
        # Default to the first veg type in the system
        veg = VegetationType.objects.filter(site=self.site, is_negative=False).first()

        if self.geometry:
            try:
                veg = vegetation.spaces.get(geometry__intersects=self.geometry.centroid)
                veg = veg.get_vegetation_type()
            except:
                veg = VegetationType.objects.filter(site=self.site, is_negative=False).first()

        self.vegetation_type = veg

        super().save(*args, **kwargs)


    def process_location_file(self):
        """
        Returns (True, None) on success.
        Returns (False, "error message") on failure.
        """
        try:
            # Save the geometry in the model
            location_file_path = self.location_file.path
            directory = f"/tmp/kmz_extracted_{self.id}"
            with zipfile.ZipFile(location_file_path, "r") as kmz:
                kmz.extractall(directory)

            # Find the KML file in the extracted contents
            kml_file_path = None
            for file in os.listdir(directory):
                if file.endswith(".kml"):
                    kml_file_path = os.path.join(directory, file)
                    break

            # Read the KML file and extract geometry
            if kml_file_path:

                tree = ET.parse(kml_file_path)
                root = tree.getroot()

                # Extract coordinates from KML (assuming simple KML with <coordinates> tag)
                coordinates = root.findall('.//{http://www.opengis.net/kml/2.2}coordinates')[0].text.strip().split()

                # Convert to a list of tuples of coordinates
                coords = [(float(c.split(',')[0]), float(c.split(',')[1])) for c in coordinates]

                # Create geometry (assuming it's a polygon)
                polygon = geos.Polygon(coords)

                self.geometry = polygon
                self.save()
                return True, None

            else:

                return False, _("No KML file found. Is this a valid KMZ file?")

        except Exception as e:

            return False, _("We were unable to save the coordinates, please make sure it is a valid KMZ file. Error: ") + str(e)

class Event(models.Model):
    name = models.CharField(max_length=255, db_index=True)
    content = models.TextField(null=True, blank=True)
    photo = models.ForeignKey("Photo", on_delete=models.CASCADE, null=True, blank=True, related_name="events")
    start = models.DateTimeField(null=True, blank=True)
    end = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.name

class Genus(models.Model):
    name = models.CharField(max_length=255)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "Genera"

    def get_absolute_url(self):
        return reverse("genus", args=[self.id])

class Family(models.Model):
    name = models.CharField(max_length=255)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]

    def get_absolute_url(self):
        return reverse("family", args=[self.id])

class Redlist(models.Model):
    name = models.CharField(max_length=255)
    code = models.CharField(max_length=2)
    css = models.CharField(max_length=10, null=True, blank=True)

    def __str__(self):
        return f"{self.name} ({self.code})"

    @property
    def get_code(self):
        return mark_safe(f"<span class='badge bg-{self.css}'>{self.code}</span>")

    @property
    def formatted(self):
        return mark_safe(f"{self.get_code} {self.name}")

    class Meta:
        verbose_name_plural = "Redlist"

class VegetationType(models.Model):
    name = models.CharField(max_length=255, db_index=True)
    description = models.TextField(null=True, blank=True)
    redlist = models.ForeignKey(Redlist, on_delete=models.SET_NULL, null=True)
    feature = models.ForeignKey("SpeciesFeatures", on_delete=models.SET_NULL, null=True)
    slug = models.SlugField(max_length=255)
    spaces = models.ManyToManyField(ReferenceSpace, blank=True, limit_choices_to={"source_id": 983172})
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="vegetation_types")
    is_negative = models.BooleanField(db_index=True, default=False, help_text="Indicates that this is e.g. alien / invasive vegetation")
    negative_points = models.SmallIntegerField(db_index=True, null=True, blank=True, help_text="The number of negative point for each species in the garden (negative veg. type)")
    minimum_species = models.PositiveSmallIntegerField(db_index=True, null=True, blank=True, help_text="The minimum number of species needed for a top-score (positive veg. type)")
    meta_data = models.JSONField(null=True, blank=True)

    def __str__(self):
        return self.name

    def get_absolute_url(self):
        return reverse("vegetation_type", args=[self.slug])

    @property
    def score_per_species(self):
        return 100/self.minimum_species if self.minimum_species else None

    class Meta:
        ordering = ["is_negative", "name"]

class FeatureGroup(models.Model):
    name = models.CharField(max_length=255, db_index=True)

    def __str__(self):
        return self.name

class SpeciesFeatures(models.Model):
    name = models.CharField(max_length=255, db_index=True)

    # Remove after online migration is done
    class SpeciesType(models.IntegerChoices):
        WILDLIFE = 1, _("Wildlife supported")
        SITE = 2, _("Tolerances & suitability")
        GROWTH = 3, _("Growth features")
        SOCIAL = 4, _("Social features")
        HABITAT = 5, _("Habitats")
        ASPECT = 6, _("Aspect")
        TYPE = 7, _("Plant types")
        SUCCESSION = 8, _("Succession")
        SOIL = 9, _("Soils")
        CLASSIFICATION = 10, _("Spatial classification")

    species_type = models.IntegerField(choices=SpeciesType.choices, db_index=True, default=0) # Drop after online migration is done
    feature_group = models.ForeignKey(FeatureGroup, on_delete=models.PROTECT, null=True)
    site = models.ManyToManyField(Site, blank=True, through="FeatureSiteScore")
    icon = models.CharField(max_length=50, null=True, blank=True, help_text="Enter all the classes we need to add to the <i> tag")
    icon_svg = models.TextField(null=True, blank=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["species_type", "name"]

    @property
    def color(self):
        colors = {
            1: "rose",
            2: "sky",
            3: "amber",
            4: "stone",
            5: "lime",
            6: "pink",
            7: "fuchsia",
            8: "amber",
            9: "lime",
            10: "purple",
        }
        return colors[self.species_type]
        
    def _generate_icon(self, label=False):
        color = self.color
        icon = ""
        style = ""
        if self.icon:
            icon = f'<i class="{self.icon} text-lg" title="{self.name}"></i>'
        elif self.icon_svg:
            icon = self.icon_svg
            style = 'style="position:relative;top:3px"'
        elif not label:
            icon = self.name

        if label:
            label = f'<span class="pl-1">{self.name}</span>'
            margin = "mb-1"
        else:
            label = ""
            margin = ""

        tag = f'<span {style} class="badge bg-{color}-100 text-{color}-700 {margin}">{icon} {label}</span>'
        if not label:
            tag += f'<span class="sr-only">{self.name}</span>' # Add the name for screenreaders if not printed on the page
        return mark_safe(tag)

    @property
    def get_icon(self):
        return self._generate_icon()

    @property
    def get_text_icon(self):
        return self._generate_icon(True)

class FeatureSiteScore(models.Model):
    feature = models.ForeignKey(SpeciesFeatures, related_name="score", on_delete=models.CASCADE)
    site = models.ForeignKey(Site, on_delete=models.CASCADE)
    points = models.SmallIntegerField(db_index=True, default=1)

class Species(models.Model):
    name = models.CharField(max_length=255, unique=True, db_index=True)
    redlist = models.ForeignKey(Redlist, on_delete=models.CASCADE, null=True, blank=True)
    links = models.JSONField(null=True, blank=True)
    site = models.ManyToManyField(Site, blank=True)

    animals = models.JSONField(null=True, blank=True)
    soils = models.JSONField(null=True, blank=True)
    properties = models.JSONField(null=True, blank=True)

    genus = models.ForeignKey(Genus, on_delete=models.CASCADE, related_name="species")
    family = models.ForeignKey(Family, on_delete=models.CASCADE, null=True, blank=True, related_name="species")
    features = models.ManyToManyField(SpeciesFeatures, blank=True, related_name="species")
    vegetation_types = models.ManyToManyField(VegetationType, blank=True, related_name="species")
    photo = models.ForeignKey("Photo", on_delete=models.SET_NULL, null=True, blank=True, related_name="main_species")
    colors = models.ManyToManyField(Color, blank=True, related_name="species")

    flowering = ArrayField(models.PositiveSmallIntegerField(choices=MONTH_CHOICES), blank=True, default=list)
    meta_data = models.JSONField(null=True, blank=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "Species"

    def save(self, *args, **kwargs):
        # If the genus is not set, let's look it up and save (and add if need be)
        if not self.genus_id:
            name = self.name
            genus = Genus.objects.filter(name=name.split()[0])
            if genus:
                genus = genus[0]
            else:
                genus = Genus.objects.create(name=name.split()[0])
            self.genus = genus
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("species", args=[self.id])

    @property
    def get_photo_medium(self):
        if self.photo:
            return self.photo.image.medium.url
        else:
            return settings.MEDIA_URL + "placeholder.png"

    @property
    def thumbnail(self):
        if self.photo:
            return self.photo.thumbnail
        else:
            return settings.MEDIA_URL + "placeholder.png"

    @property
    def old(self):
        return self.meta_data.get("original")

    def get_links(self):
        links = {}
        if self.links:
            for link in self.links:
                if "wikipedia" in link:
                    links["Wikipedia"] = link
                elif "pza" in link:
                    links["PlantZA"] = link
                elif "redlist" in link:
                    links["Redlist"] = link
                elif "inaturalist" in link:
                    links["iNaturalist"] = link
                else:
                    links[link] = link
        return links

    @property
    def name_en(self):
        try:
            return self.texts.get(language_id=1).common_name
        except:
            return None

    @property
    def flowering_months(self):
        return [dict(MONTH_CHOICES)[month] for month in sorted(self.flowering)]

    @property
    def inat_id(self):
        try:
            return self.meta_data["inat"]["id"]
        except:
            return None

    def get_taxa_info(self):

        error = None
        taxon_id = self.inat_id

        # If we don't have any info yet, then we need to look up the info by using the name
        if not taxon_id:

            inat_base_url = "https://api.inaturalist.org/v1/taxa"

            if not self.meta_data:
                self.meta_data = {}

            try:
                response = requests.get(inat_base_url, params={"q": self.name, "limit": 1})
                if response.status_code == 200:
                    data = response.json()
                    if "results" in data and data["results"]:
                        species_info = data["results"][0]
                        self.meta_data["inat"] = species_info
                        self.meta_data.pop("inat_error", None)
                        taxon_id = species_info["id"]

                        if not self.links:
                            self.links = [f"https://www.inaturalist.org/taxa/{taxon_id}"]
                        elif not any("inaturalist" in link for link in self.links):
                            self.links.append(f"https://www.inaturalist.org/taxa/{taxon_id}")
                        if not any("wikipedia.org" in link for link in self.links) and species_info["wikipedia_url"]:
                            self.links.append(species_info["wikipedia_url"])

                        self.save()
                    else:
                        error = "No information was returned"
                else:
                    error = f"Error: {response.status_code}"
            except Exception as e:
                error = f"An error occurred: {e}"

        # Once we have the taxon id, we can fetch the full info from iNat
        if taxon_id:
            base_url = f"https://api.inaturalist.org/v1/taxa/{taxon_id}"

            try:
                response = requests.get(base_url)
                
                if response.status_code == 200:
                    data = response.json()
                    
                    if "results" in data and data["results"]:
                        info = data["results"][0]
                        self.meta_data["inat"] = info
                        self.meta_data["inat_error"] = None

                        # If no family is set, let's get if from iNat
                        if not self.family_id:
                            family = None
                            for each in info["ancestors"]:
                                if each["rank"] == "family":
                                    family = each["name"]
                            if family:
                                family, created = Family.objects.get_or_create(name=family)
                                self.family = family

                        # If there is no common name in EN, we save it
                        if "preferred_common_name" in info and info["preferred_common_name"] and not self.name_en:
                            species_text, created = SpeciesText.objects.get_or_create(species=self, language_id=1)
                            species_text.common_name = info["preferred_common_name"]
                            cn = species_text.common_name
                            cn = cn.lower()
                            if cn == species_text.common_name:
                                # All small-caps so let's change that
                                species_text.common_name = cn.title()
                            species_text.save()
                            
                        self.save()
                        self.load_inat_photos()
                        return True

                    else:
                        error = "No information was returned"
                else:
                    error = f"Error: {response.status_code}"
            except Exception as e:
                error = f"An error occurred: {e}"

        if error:
            self.meta_data["inat_error"] = error
            self.save()
            return False

    def load_inat_photos(self):

        # Remove existing photo if it's one of the pics we'll delete
        # For some reason we otherwise get an error further below
        if self.photo and self.photo.source == "inaturalist":
            self.photo = None
            self.save()

        Photo.objects.filter(species=self, source="inaturalist").delete()

        latest_position = Photo.objects.filter(species=self).order_by("-position")
        pos = 0
        if latest_position:
            pos = latest_position[0].position

        if self.inat_photos:
            for photo_detail in self.inat_photos:
                photo = photo_detail["photo"]

                if photo["license_code"]:
                    pos += 1

                    new_photo = Photo.objects.create(
                        author = photo["attribution"],
                        image_inat = photo,
                        license_code = photo["license_code"],
                        species = self,
                        position = pos,
                        source = "inaturalist",
                    )

                    if not self.photo_id:
                        self.photo = new_photo

            self.meta_data["pics_imported"] = True
            self.save()

    def get_common_names(self):
        taxon_id = self.inat_id
        base_url = f"https://api.inaturalist.org/v1/taxa/{self.inat_id}?all_names=true"
        error = None

        try:
            response = requests.get(base_url)
            
            if response.status_code == 200:
                locales = [lang.lexicon_code for lang in Language.objects.all()]
                data = response.json()
                names = data["results"][0]["names"]
                self.meta_data["inat_names"] = names
                self.meta_data["inat_active_names"] = [n for n in names if n["lexicon"] in locales and n["is_valid"]]
                self.meta_data["inat_error"] = None
                self.save()
                return True
            else:
                error = f"Error: {response.status_code}"
        except Exception as e:
            error = f"An error occurred: {e}"

        if error:
            self.meta_data["inat_error"] = error
            self.save()
            return False

    @property
    def inat_photos(self):
        try:
            return self.meta_data["inat"]["taxon_photos"]
        except:
            return None

    @property
    def get_sanbi_conservation_status(self):
        try:
            for each in self.meta_data["inat"]["conservation_statuses"]:
                if "SANBI" in each["authority"]:
                    return each["status"]
        except:
            return None

    @property
    def get_conservation_status(self):
        try:
            return self.meta_data["inat"]["conservation_status"]["status"]
        except:
            return None

class SpeciesText(models.Model):
    species = models.ForeignKey(Species, on_delete=models.CASCADE, related_name="texts")
    language = models.ForeignKey(Language, on_delete=models.CASCADE)
    common_name = models.CharField(max_length=255, null=True, blank=True)
    description = models.TextField(null=True, blank=True)
    summary_wikipedia = models.TextField(null=True, blank=True)
    description_wikipedia = models.TextField(null=True, blank=True)
    alternative_names = models.CharField(max_length=255, null=True, blank=True)
    propagation_seed = models.TextField(null=True, blank=True)
    propagation_cutting = models.TextField(null=True, blank=True)

class SpeciesVegetationTypeLink(models.Model):
    species = models.ForeignKey(Species, on_delete=models.CASCADE, related_name="species_links")
    vegetation_type = models.ForeignKey(VegetationType, on_delete=models.CASCADE)
    file = models.ForeignKey(Attachment, on_delete=models.CASCADE, related_name="species")

class SpeciesSynonym(models.Model):
    name = models.CharField(max_length=255, unique=True)
    species = models.ForeignKey(Species, on_delete=models.CASCADE)

class Photo(models.Model):
    description = models.TextField(null=True, blank=True)
    image = StdImageField(upload_to="photos", variations={"thumbnail": (350, 350), "medium": (800, 600), "large": (1280, 1024)}, delete_orphans=True, null=True, blank=True)
    image_inat = models.JSONField(null=True, blank=True) #Dictionary with large_/small_/medium_/original_/square_url values
    position = models.PositiveSmallIntegerField(db_index=True, default=1)
    date = models.DateField(null=True)
    upload_date = models.DateTimeField(auto_now_add=True)
    author = models.CharField(max_length=255, db_index=True, null=True, blank=True)
    garden = models.ForeignKey(Garden, on_delete=models.CASCADE, null=True, blank=True, related_name="photos")
    event = models.ForeignKey(Event, on_delete=models.CASCADE, null=True, blank=True, related_name="photos")
    species = models.ForeignKey(Species, on_delete=models.CASCADE, null=True, blank=True, related_name="photos")

    LICENSE_CHOICES = [
        ("cc0", _("Creative Commons Zero (CC0)")),
        ("cc-by", _("Creative Commons Attribution (CC BY)")),
        ("cc-by-sa", _("Creative Commons Attribution-ShareAlike (CC BY-SA)")),
        ("cc-by-nc", _("Creative Commons Attribution-NonCommercial (CC BY-NC)")),
        ("cc-by-nc-sa", _("Creative Commons Attribution-NonCommercial-ShareAlike (CC BY-NC-SA)")),
        ("cc-by-nc-nd", _("Creative Commons Attribution-NonCommercial-NoDerivs (CC BY-NC-ND)")),
        ("cc-by-nd", _("Creative Commons Attribution-NoDerivs (CC BY-ND)")),
        ("all-rights-reserved", _("All Rights Reserved")),
    ]
    license_code = models.CharField(max_length=20, choices=LICENSE_CHOICES, null=True, blank=True)

    SOURCE_CHOICES = [
        ("upload", "Uploaded photo"),
        ("inaturalist", "iNaturalist"),
    ]
    source = models.CharField(max_length=11, choices=SOURCE_CHOICES)

    def __str__(self):
        return f"Photo {self.id}"

    @property
    def credit(self):
        license = self.license_code
        if license:
            license = license.upper()
        return f"© {self.author} ({license})"

    @property
    def thumbnail(self):
        if self.source == "inaturalist":
            return self.image_inat["small_url"]
        else:
            return self.image.thumbnail.url

    @property
    def medium(self):
        if self.source == "inaturalist":
            return self.image_inat["medium_url"]
        else:
            return self.image.medium.url

    @property
    def large(self):
        if self.source == "inaturalist":
            return self.image_inat["large_url"]
        else:
            return self.image.large.url

    @property
    def license(self):
        license = self.license_code
        if not license:
            return None
        elif license[:2] == "cc":
            license = license.upper()
            if license[2] == "-":
                license = license[:2] + " " + license[3:]
        else:
            license = "©"
        return license

    class Meta:
        ordering = ["position", "date"]

class Corridor(models.Model):
    name = models.CharField(max_length=255)
    general_description = models.TextField(null=True, blank=True)
    social_description = models.TextField(null=True, blank=True)
    image = StdImageField(upload_to="corridors", variations={"thumbnail": (350, 350), "medium": (800, 600), "large": (1280, 1024)}, delete_orphans=True)
    wards = models.JSONField(null=True, blank=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]

    def get_absolute_url(self):
        return f"/corridors/rivers/{self.id}/"

    def get_image_size(self):
        return self.image.size/1024

class Newsletter(models.Model):
    email = models.CharField(max_length=255)
    timestamp = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.email

    class Meta:
        ordering = ["email"]

class GardenSpecies(models.Model):
    garden = models.ForeignKey(Garden, on_delete=models.CASCADE, related_name="plants")
    species = models.ForeignKey(Species, on_delete=models.CASCADE, related_name="garden_plants")
    created_at = models.DateTimeField(auto_now_add=True)
    STATUS_OPTIONS = [
        ("PRESENT", _("Currently present")),
        ("FUTURE", _("Future wish-list")),
    ]
    status = models.CharField(choices=STATUS_OPTIONS, db_index=True, max_length=10)

    class Meta:
        unique_together = ["garden", "species"]

class GardenManager(models.Model):
    name = models.CharField(max_length=255)
    email = models.CharField(max_length=255)
    garden = models.ForeignKey(Garden, on_delete=models.CASCADE, related_name="managers")
    creation_date = models.DateTimeField(auto_now_add=True)
    token = models.CharField(max_length=255, null=True, blank=True)
    token_expiration_date = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.name} manages {self.garden}"

    class Meta:
        ordering = ["garden", "name"]

class Log(models.Model):

    class LogAction(models.IntegerChoices):
        CREATE = 1, _("Create")
        UPDATE = 2, _("Update")
        DELETE = 3, _("Delete")

    action = models.IntegerField(choices=LogAction.choices, db_index=True, default=1)
    name = models.CharField(max_length=500)
    url = models.CharField(max_length=1500, null=True, blank=True)
    details = models.TextField(null=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="logs")
    date = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["date"]

    def delete(self, *args, **kwargs):
        # We should never delete log objects, so overriding this here
        return False

class MapStyle(models.Model):
    name = models.CharField(max_length=100)
    tilelayer = models.CharField(max_length=1500)
    attribution = models.CharField(max_length=1500)
    style = models.CharField(max_length=500)
    image = models.ImageField(upload_to="mapstyle")

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["name"]

    @property
    def get_tilelayer(self):
        s = self.tilelayer
        return s.replace("__MAPBOX_API_KEY__", settings.MAPBOX_API_KEY)

class Dataviz(models.Model):
    site = models.ForeignKey(Site, on_delete=models.CASCADE)
    shapefile = models.ForeignKey(Document, on_delete=models.CASCADE)
    mapstyle = models.ForeignKey(MapStyle, on_delete=models.CASCADE, null=True)
    colors = models.JSONField(null=True)
    opacity = models.PositiveSmallIntegerField(null=True)
    fill_opacity = models.PositiveSmallIntegerField(null=True)
    line_width = models.PositiveSmallIntegerField(null=True)

    def __str__(self):
        return f"Dataviz for {self.shapefile.name}"

class FileLog(models.Model):
    species = models.ForeignKey(Species, on_delete=models.CASCADE, related_name="log")
    file = models.ForeignKey(Attachment, on_delete=models.CASCADE, related_name="log")
    features = models.ManyToManyField(SpeciesFeatures, blank=True, related_name="log")
    created_at = models.DateTimeField(auto_now_add=True)
    colors = models.BooleanField(default=False)
    flowering = models.BooleanField(default=False)
    meta_data = models.JSONField(null=True, blank=True)
    user = models.ForeignKey(User, on_delete=models.PROTECT)

class DiversityCriteria(models.Model):
    feature = models.ForeignKey(SpeciesFeatures, on_delete=models.CASCADE)
    quantity = models.PositiveSmallIntegerField()
    vegetation_type = models.ForeignKey(VegetationType, on_delete=models.CASCADE, related_name="criteria")

    class Meta:
        constraints = [
            UniqueConstraint(fields=["feature", "vegetation_type"], name="unique_combo")
        ]
        ordering = ["vegetation_type", "feature__species_type", "feature__name"]

class GardeningActivity(models.Model):
    name = models.CharField(max_length=255)
    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="activities")
    position = models.PositiveSmallIntegerField(db_index=True)

    def __str__(self):
        return self.name

    class Meta:
        ordering = ["position", "name"]

class ActivityCalendar(models.Model):
    details = models.CharField(max_length=255, null=True)
    month = models.PositiveSmallIntegerField(choices=MONTH_CHOICES)
    activity = models.ForeignKey(GardeningActivity, on_delete=models.CASCADE, related_name="calendar")

    class Intensity(models.IntegerChoices):
        NOTHING = 0, _("No activity")
        LOW = 1, _("Low activity")
        MED = 2, _("Medium activity")
        HIGH = 3, _("High activity")
    intensity = models.IntegerField(choices=Intensity.choices, db_index=True)

class InventoryUnit(models.Model):
    site = models.ForeignKey(Site, on_delete=models.CASCADE, null=True, blank=True, related_name="units")
    unit = models.CharField(max_length=255)

    class Meta:
        ordering = ["unit"]

    def __str__(self):
        return self.unit

class NurseryInventory(models.Model):
    nursery = models.ForeignKey(Page, on_delete=models.CASCADE, related_name="inventory")
    species = models.ForeignKey(Species, on_delete=models.CASCADE, related_name="inventory")
    unit = models.ForeignKey(InventoryUnit, on_delete=models.CASCADE, null=True, blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    in_stock = models.BooleanField(db_index=True, null=True)

    def __str__(self):
        return str(self.species)

# E-mail quota management
class EmailQuota(models.Model):
    count = models.PositiveIntegerField(default=0)
    last_reset = models.DateTimeField(default=timezone.now)

    def is_quota_exceeded(self):
        return self.count >= settings.EMAIL_QUOTA

    @classmethod
    def get_quota(cls):
        quota, created = cls.objects.get_or_create(pk=1)
        return quota

@receiver(pre_send)
def handle_quota_limit(sender, message, **kwargs):
    quota = EmailQuota.get_quota()
    now = timezone.now()

    # Reset if the current year/month is different from the last record
    if (now.year, now.month) != (quota.last_reset.year, quota.last_reset.month):
        quota.count = 0
        quota.last_reset = now
        quota.save()

    if quota.is_quota_exceeded():
        raise AnymailCancelSend("Monthly limit reached.")

@receiver(post_send)
def track_sent_emails(sender, message, status, **kwargs):
    quota = EmailQuota.get_quota()
    quota.count += 1
    quota.save()
