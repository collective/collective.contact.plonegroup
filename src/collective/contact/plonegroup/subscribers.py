from Acquisition import aq_get
from collective.contact.plonegroup import _
from collective.contact.plonegroup.config import get_registry_organizations
from collective.contact.plonegroup.config import PLONEGROUP_ORG
from collective.contact.plonegroup.interfaces import INotPloneGroupContact
from collective.contact.plonegroup.interfaces import IPloneGroupContact
from collective.contact.plonegroup.utils import get_all_suffixes
from collective.contact.plonegroup.utils import get_breaches_for_obj
from plone import api
from plone.app.linkintegrity.handlers import removedContent
from plone.app.linkintegrity.utils import linkintegrity_enabled
from plone.base.utils import base_hasattr
from plone.base.utils import safe_text
from plone.behavior.interfaces import IBehavior
from plone.dexterity.interfaces import IDexterityContent
from plone.dexterity.interfaces import IDexterityFTI
from Products.statusmessages.interfaces import IStatusMessage
from zExceptions import Redirect
from zope.component import getMultiAdapter
from zope.component import getUtility
from zope.component import queryUtility
from zope.interface import alsoProvides
from zope.interface import noLongerProvides
from zope.lifecycleevent.interfaces import IObjectRemovedEvent
from zope.schema import getFieldsInOrder
from zope.schema.interfaces import IChoice
from zope.schema.interfaces import ICollection
from zope.schema.interfaces import IText


def search_value_in_objects(s_obj, ref, p_types=[], type_fields={}):
    """Searching a value (reference to an object like id or uid) in fields of objects. Add breachs if found...

    :param s_obj: the object that is maybe referenced in another objects fields
    :param ref: the value to search in field
    :param p_types: portal_types that will be only searched
    :param type_fields: dict containing as key portal_type and as value a list of fields that must be searched.
                        If a portal_type is not given, all fields will be searched
    """
    # we check all dexterity objects fields to see if ref is used in
    # we can't check only fields using plonegroup vocabulary because maybe another vocabulary name is used
    # this can be long but this operation is not made so often

    request = aq_get(s_obj, "REQUEST", None)
    if not request:
        return
    try:
        catalog = api.portal.get_tool("portal_catalog")
    except api.portal.CannotGetPortalError:
        # When deleting site, the portal is no more found...
        return

    def list_fields(ptype, filter_interfaces=(IText, ICollection, IChoice)):
        """return for the portal_type the selected fields"""
        if ptype not in type_fields:
            type_fields[ptype] = []
            fti = getUtility(IDexterityFTI, name=ptype)
            for name, fld in getFieldsInOrder(fti.lookupSchema()):
                for iface in filter_interfaces:
                    if iface.providedBy(fld) and name not in type_fields[ptype]:
                        type_fields[ptype].append(name)
                        break
            # also lookup behaviors
            for behavior_id in fti.behaviors:
                behavior = queryUtility(IBehavior, behavior_id)
                if behavior is None:
                    continue
                behavior = behavior.interface
                for name, fld in getFieldsInOrder(behavior):
                    for iface in filter_interfaces:
                        if iface.providedBy(fld) and name not in type_fields[ptype]:
                            type_fields[ptype].append(name)
                            break
        return type_fields[ptype]

    def check_value(val):
        if isinstance(val, str) and val == ref:
            return True
        return False

    def check_attribute(val):
        """check the attribute value and walk in it"""
        if isinstance(val, dict):
            for v in list(val.values()):
                res = check_attribute(v)
                if res:
                    return res
        elif isinstance(val, (str, bytes)):
            if check_value(val):
                res = [val]
                return res
        elif base_hasattr(val, "__iter__"):
            for v in val:
                res = check_attribute(v)
                if res:
                    return res
        elif check_value(val):
            res = [val]
            return res
        return []

    breaches = []
    criteria = {"object_provides": IDexterityContent.__identifier__}
    if p_types:
        criteria["portal_type"] = p_types
    for brain in catalog.unrestrictedSearchResults(**criteria):
        obj = brain._unrestrictedGetObject()
        if obj == s_obj:
            continue
        ptype = obj.portal_type
        for attr in list_fields(ptype):
            if base_hasattr(obj, attr):
                res = check_attribute(getattr(obj, attr))
                if res:
                    breaches.append(obj)
                    break
    return breaches


def objectRemoved(obj, event):
    """
    Ensure linkintegrity is called for removed organization integrity.
    """
    removedContent(obj, event)


def plonegroupuserlink_modified(contact, event):
    """React when a IPlonegroupUserLink is modified.
    Handled only person content type for now"""
    if contact.portal_type != "person":
        return
    mod_attr = [
        name
        for at in getattr(event, "descriptions", [])
        if base_hasattr(at, "attributes")
        for name in at.attributes
    ]
    if "IPlonegroupUserLink.userid" in mod_attr:
        for hp in contact.objectValues():
            hp.reindexObject(["userid"])


def plonegroup_contact_transition(contact, event):
    """
    React when a IPloneGroupContact transition is done
    """
    if event.transition and event.transition.id == "deactivate":
        # check if the transition is selected
        errors = []
        if contact.UID() in get_registry_organizations():
            errors.append(_("This contact is selected in configuration"))
        elif linkintegrity_enabled():
            # look for breaches and manually raise an exception
            breaches = get_breaches_for_obj(contact)
            if breaches:
                errors.append(
                    _(
                        "This contact is used in following content: ${items}",
                        mapping={
                            "items": ", ".join(
                                [
                                    '<a href="{}" target="_blank">{}</a>'.format(
                                        i["url"], i["title"]
                                    )
                                    for i in breaches
                                ]
                            )
                        },
                    )
                )
        if errors:
            smi = IStatusMessage(contact.REQUEST)
            smi.addStatusMessage(_("You cannot deactivate this item !"), type="error")
            smi.addStatusMessage(errors[0], type="error")
            view_url = getMultiAdapter(
                (contact, contact.REQUEST), name="plone_context_state"
            ).view_url()
            # contact.REQUEST['RESPONSE'].redirect(view_url)
            raise Redirect(view_url)


def mark_organization(contact, event):
    """Set a marker interface on contact content."""
    if IObjectRemovedEvent.providedBy(event):
        return
    if "/%s" % PLONEGROUP_ORG in contact.absolute_url_path():
        if not IPloneGroupContact.providedBy(contact):
            alsoProvides(contact, IPloneGroupContact)
        if INotPloneGroupContact.providedBy(contact):
            noLongerProvides(contact, INotPloneGroupContact)
    else:
        if not INotPloneGroupContact.providedBy(contact):
            alsoProvides(contact, INotPloneGroupContact)
        if IPloneGroupContact.providedBy(contact):
            noLongerProvides(contact, IPloneGroupContact)

    contact.reindexObject(idxs="object_provides")


def group_deleted(event):
    """
    Raises exception if group cannot be deleted
    """
    group = event.principal
    portal = api.portal.get()
    request = portal.REQUEST

    parts = group.split("_")
    if len(parts) == 1:
        return
    org_uid = parts[0]
    group_suffix = "_".join(parts[1:])
    if org_uid in get_registry_organizations() and group_suffix in get_all_suffixes(
        org_uid
    ):
        orga = api.content.find(UID=org_uid)[0].getObject()
        api.portal.show_message(
            message=_(
                "You cannot delete the group '${group}', linked to used organization "
                "'${orga}'.",
                mapping={"group": group, "orga": safe_text(orga.Title())},
            ),
            request=request,
            type="error",
        )
        raise Redirect(request.get("ACTUAL_URL"))
